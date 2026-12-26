"""M07B API validation tests (task 06, ADR 0010).

Malformed-input and structural-validation coverage for the router factory in
roleradar/api/applications.py, using the synthetic doubles from
tests/test_m07b_api.py (no database, no provider calls, synthetic data only).

Covered here: malformed JSON and wrong strict types, forbidden extra fields
(including provider snapshots and identity/status injection), the 16 KiB
UTF-8 byte budget (413, including multibyte overflow and the exact
boundary), explicit route-ID and query-integer parsing, router-level
structural checks (blank/oversized fact IDs, cross-kind duplicates,
duplicate capture IDs, draft/outer revision equality), the rule that
malformed cases pass no writes to the service, and missing-document
acknowledgments enforced at the service boundary (mapped, not duplicated).
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import HTTPException

from roleradar.api.applications import bind_application_guard
from roleradar.applications.contracts import MAX_REQUEST_BYTES, ApplicationError
from roleradar.applications.ports import ApplicationRouterFactory
from tests.test_m07b_api import (
    GuardDouble,
    assert_sanitized_error,
    json_bytes,
    make_stack,
    post_json,
    put_json,
)


def _mutate(client: Any, method: str, path: str, payload: object) -> Any:
    return getattr(client, method)(
        path, content=json_bytes(payload), headers={"content-type": "application/json"}
    )


# --- Malformed bodies ------------------------------------------------------------


def test_malformed_json_is_sanitized_422_and_reaches_no_service() -> None:
    client, service, _identity, guard = make_stack()
    resp = client.post(
        "/applications", content=b"{not json", headers={"content-type": "application/json"}
    )
    assert_sanitized_error(resp, 422, "validation_error")
    assert service.calls == []
    assert len(guard.calls) == 1  # the guard ran before parsing


def test_non_dict_json_body_is_rejected() -> None:
    client, service, _identity, _guard = make_stack()
    for raw in (b"[1, 2]", b'"just a string"', b"42", b"null", b"true"):
        resp = client.post(
            "/applications", content=raw, headers={"content-type": "application/json"}
        )
        assert_sanitized_error(resp, 422, "validation_error")
    assert service.calls == []


def test_invalid_utf8_body_is_rejected_without_echo() -> None:
    client, service, _identity, _guard = make_stack()
    resp = client.post(
        "/applications",
        content=b'{"target_handle": 1, "basis": "\xff\xfe"}',
        headers={"content-type": "application/json"},
    )
    assert_sanitized_error(resp, 422, "validation_error")
    assert service.calls == []


def test_strict_types_are_not_coerced() -> None:
    """StrictInt/StrictBool/enum fields reject coercible lookalikes."""
    client, service, _identity, _guard = make_stack()
    cases = [
        ("post", "/applications", {"target_handle": "5001", "basis": "x"}),
        ("post", "/applications", {"target_handle": True, "basis": "x"}),
        ("post", "/applications", {"target_handle": 0, "basis": "x"}),
        ("post", "/applications", {"target_handle": 5001, "basis": ""}),
        ("put", "/career-profile", {"revision": "3"}),
        ("put", "/career-profile", {"revision": 3, "confirmed_clear": "yes"}),
        ("put", "/career-profile", {"revision": 3, "confirmed_clear": 1}),
        ("put", "/applications/1", {"revision": 2.0}),
        ("put", "/applications/1", {"revision": 2, "reminder_date": 0}),
        ("put", "/applications/1", {"revision": 2, "reminder_date": "2027-13-45"}),
        ("put", "/applications/1", {"revision": 2, "reminder_date": "2027-01-15T00:00:00Z"}),
        ("post", "/applications/1/status", {"revision": 2, "to_status": "hired"}),
        ("post", "/applications/1/status", {"revision": 2, "to_status": 5}),
        (
            "post",
            "/applications/1/status",
            {"revision": 2, "to_status": "applied", "confirm_submit": "true"},
        ),
        ("post", "/applications/1/delete", {"revision": 2, "confirm": "yes"}),
        ("post", "/applications/1/delete", {"revision": 2, "confirm": 1}),
        ("post", "/applications/1/delete", {"revision": 0, "confirm": True}),
    ]
    for method, path, payload in cases:
        resp = _mutate(client, method, path, payload)
        assert_sanitized_error(resp, 422, "validation_error"), (method, path, payload)
    assert service.calls == []


def test_forbidden_extra_fields_including_provider_snapshots() -> None:
    """Extra keys — provider payloads, catalog identity, status injection —
    are forbidden on every input model and never echoed back."""
    client, service, _identity, _guard = make_stack()
    secret = "PROVIDER-SECRET-9c27"
    cases = [
        ("post", "/applications", {"target_handle": 1, "basis": "x", "title": secret}),
        ("post", "/applications", {"target_handle": 1, "basis": "x", "provider_payload": {}}),
        ("post", "/applications", {"target_handle": 1, "basis": "x", "listing_url": secret}),
        ("put", "/career-profile", {"revision": 1, "provider_snapshot": secret}),
        ("put", "/career-profile", {"revision": 1, "inferred_skills": [secret]}),
        ("put", "/applications/1", {"revision": 1, "status": "applied"}),
        ("put", "/applications/1", {"revision": 1, "identity": {"state": "resolved"}}),
        ("put", "/applications/1", {"revision": 1, "role_context": {"title": secret}}),
        (
            "put",
            "/applications/1",
            {"revision": 1, "draft": {"revision": 1, "provider_payload": secret}},
        ),
        (
            "put",
            "/applications/1",
            {"revision": 1, "draft": {"revision": 1, "snapshot": {"facts": [secret]}}},
        ),
        (
            "post",
            "/applications/1/status",
            {"revision": 1, "to_status": "applied", "notes": secret},
        ),
        ("post", "/applications/1/delete", {"revision": 1, "confirm": True, "reason": secret}),
    ]
    for method, path, payload in cases:
        resp = _mutate(client, method, path, payload)
        assert_sanitized_error(resp, 422, "validation_error"), (method, path, payload)
        assert secret not in resp.text
    assert service.calls == []


# --- Request byte budget (413) ------------------------------------------------------


def test_over_budget_body_answers_413_before_parsing() -> None:
    client, service, _identity, guard = make_stack()
    # Valid JSON shape but far over the 16 KiB budget.
    payload = {"revision": 1, "display_name": "y" * (MAX_REQUEST_BYTES + 1)}
    resp = put_json(client, "/career-profile", payload)
    assert_sanitized_error(resp, 413, "body_too_large")
    assert service.calls == []
    assert len(guard.calls) == 1


def test_utf8_multibyte_overflow_answers_413() -> None:
    """Character count within field limits, UTF-8 bytes over the budget:
    the cap applies to the encoded body, not the character count."""
    client, service, _identity, _guard = make_stack()
    # 9000 two-byte characters = 18000 UTF-8 bytes > 16384, while the
    # character count stays far below the byte budget.
    payload = {"target_handle": 1, "basis": "é" * 9000}
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    assert len(raw) > MAX_REQUEST_BYTES
    assert len(raw.decode("utf-8")) < MAX_REQUEST_BYTES
    resp = client.post("/applications", content=raw, headers={"content-type": "application/json"})
    assert_sanitized_error(resp, 413, "body_too_large")
    assert service.calls == []


def _padded_update_body(target_bytes: int) -> bytes:
    """A structurally valid UpdateApplicationRequest padded to an exact byte
    size via draft overrides (each cv_line/evidence within its 5000-char
    bound, keys within 1-64 chars, draft revision equal to the outer one)."""

    def build(entries: list[tuple[int, int]]) -> bytes:
        overrides = {
            f"fact-{i}": {"included": True, "cv_line": "C" * a, "evidence": "E" * b}
            for i, (a, b) in enumerate(entries)
        }
        return json_bytes({"revision": 1, "draft": {"revision": 1, "overrides": overrides}})

    entries: list[tuple[int, int]] = []
    while True:
        current = len(build(entries))
        deficit = target_bytes - current
        if deficit == 0:
            return build(entries)
        if entries:
            a, b = entries[-1]
            room = (5000 - a) + (5000 - b)
            if 0 < deficit <= room:
                grow = min(deficit, 5000 - a)
                entries[-1] = (a + grow, b + (deficit - grow))
                return build(entries)
        probe = len(build([*entries, (0, 0)])) - current
        if deficit < probe:
            raise AssertionError("target too close to the current body to pad exactly")
        full = len(build([*entries, (5000, 5000)])) - current
        entries.append((5000, 5000) if deficit >= full else (0, 0))


def test_exact_byte_budget_boundary() -> None:
    """Exactly MAX_REQUEST_BYTES passes the cap (and validates); one byte
    more answers 413."""
    client, service, _identity, _guard = make_stack()
    at_cap = _padded_update_body(MAX_REQUEST_BYTES)
    assert len(at_cap) == MAX_REQUEST_BYTES
    resp = client.put(
        "/applications/101", content=at_cap, headers={"content-type": "application/json"}
    )
    assert resp.status_code == 200, resp.text
    assert len(service.calls_named("update_application")) == 1

    over_cap = _padded_update_body(MAX_REQUEST_BYTES + 1)
    assert len(over_cap) == MAX_REQUEST_BYTES + 1
    resp = client.put(
        "/applications/101", content=over_cap, headers={"content-type": "application/json"}
    )
    assert_sanitized_error(resp, 413, "body_too_large")
    assert len(service.calls_named("update_application")) == 1  # no second write


# --- Route ID parsing ------------------------------------------------------------


def test_missing_nonpositive_and_malformed_route_ids() -> None:
    client, service, identity, _guard = make_stack()
    for path in (
        "/applications/0",
        "/applications/-1",
        "/applications/abc",
        "/applications/1.5",
        "/applications/ 1",
        "/applications/99999999999999999999999999",
        "/applications/\u0966",  # non-ASCII digits (Devanagari zero)
    ):
        resp = client.get(path)
        assert_sanitized_error(resp, 422, "validation_error"), path
    for path in ("/applications/0", "/applications/abc"):
        resp = _mutate(client, "put", path, {"revision": 1})
        assert_sanitized_error(resp, 422, "validation_error"), path
        resp = _mutate(client, "post", f"{path}/status", {"revision": 1, "to_status": "applied"})
        assert_sanitized_error(resp, 422, "validation_error"), path
        resp = _mutate(client, "post", f"{path}/delete", {"revision": 1, "confirm": True})
        assert_sanitized_error(resp, 422, "validation_error"), path
    for handle in ("0", "-3", "abc", "99999999999999999999999999"):
        resp = client.get(f"/applications/entry/{handle}")
        assert_sanitized_error(resp, 422, "validation_error"), handle
    # No read or write reached the service or identity port.
    assert service.calls == []
    assert identity.calls == []


def test_valid_route_ids_reach_the_service() -> None:
    client, service, identity, _guard = make_stack()
    assert client.get("/applications/101").status_code == 200
    assert client.get("/applications/entry/5001").status_code == 200
    assert service.calls_named("get_application")[0][1] == 101
    assert identity.calls[0][1][1] == 5001


# --- Query parsing ------------------------------------------------------------------


def test_list_query_validation() -> None:
    client, service, _identity, _guard = make_stack()
    bad_queries = [
        "limit=0",
        "limit=51",
        "limit=abc",
        "limit=1.5",
        "limit=-1",
        "limit=+5",
        "limit= 5",
        "limit=1&limit=2",
        "offset=-1",
        "offset=abc",
        "offset=1&offset=2",
        "status=bogus",
        "status=PREPARING",
        "status=preparing&status=applied",
        "unknown=1",
        "limit=10&unknown=1",
    ]
    for query in bad_queries:
        resp = client.get(f"/applications?{query}")
        assert_sanitized_error(resp, 422, "validation_error"), query
    assert service.calls == []


def test_list_query_accepts_boundary_values() -> None:
    client, service, _identity, _guard = make_stack()
    resp = client.get("/applications?limit=1&offset=0")
    assert resp.status_code == 200
    resp = client.get("/applications?limit=50&offset=0&status=withdrawn")
    assert resp.status_code == 200
    queries = [args[1] for args in service.calls_named("list_applications")]
    assert (queries[0].limit, queries[0].offset) == (1, 0)
    assert (queries[1].limit, queries[1].offset, queries[1].status) == (50, 0, "withdrawn")


# --- Router-level structural checks ---------------------------------------------------


def test_draft_revision_must_equal_outer_revision() -> None:
    client, service, _identity, _guard = make_stack()
    payload = {"revision": 2, "draft": {"revision": 3, "cv_text": "synthetic"}}
    resp = put_json(client, "/applications/101", payload)
    assert_sanitized_error(resp, 422, "validation_error")
    assert service.calls == []
    # Matching revisions pass through to the service.
    payload = {"revision": 2, "draft": {"revision": 2, "cv_text": "synthetic"}}
    resp = put_json(client, "/applications/101", payload)
    assert resp.status_code == 200
    assert len(service.calls_named("update_application")) == 1


def test_capture_fields_must_appear_together() -> None:
    client, service, _identity, _guard = make_stack()
    for draft in (
        {"revision": 2, "capture_profile_revision": 3},
        {"revision": 2, "capture_fact_ids": ["exp-01"]},
    ):
        resp = put_json(client, "/applications/101", {"revision": 2, "draft": draft})
        assert_sanitized_error(resp, 422, "validation_error")
    assert service.calls == []


def test_duplicate_capture_ids_rejected() -> None:
    client, service, _identity, _guard = make_stack()
    draft = {
        "revision": 2,
        "capture_profile_revision": 3,
        "capture_fact_ids": ["exp-01", "exp-01"],
    }
    resp = put_json(client, "/applications/101", {"revision": 2, "draft": draft})
    assert_sanitized_error(resp, 422, "validation_error")
    assert service.calls == []


def test_duplicate_selected_order_rejected() -> None:
    client, service, _identity, _guard = make_stack()
    draft = {"revision": 2, "selected_order": ["exp-01", "exp-01"]}
    resp = put_json(client, "/applications/101", {"revision": 2, "draft": draft})
    assert_sanitized_error(resp, 422, "validation_error")
    assert service.calls == []


def test_blank_and_oversized_fact_ids_rejected() -> None:
    client, service, _identity, _guard = make_stack()
    blank = "   "
    oversized = "x" * 65
    drafts = [
        {"revision": 2, "selected_order": [blank]},
        {"revision": 2, "selected_order": [oversized]},
        {"revision": 2, "capture_profile_revision": 3, "capture_fact_ids": [blank]},
        {"revision": 2, "capture_profile_revision": 3, "capture_fact_ids": [oversized]},
        {"revision": 2, "overrides": {blank: {"included": True}}},
        {"revision": 2, "overrides": {oversized: {"included": True}}},
    ]
    for draft in drafts:
        resp = put_json(client, "/applications/101", {"revision": 2, "draft": draft})
        assert_sanitized_error(resp, 422, "validation_error"), draft
    # Profile fact inputs: blank fact_id (oversized is contract-enforced).
    profile = {
        "revision": 1,
        "education": [{"fact_id": blank, "institution": "X"}],
        "experience": [],
        "skills": [],
    }
    resp = put_json(client, "/career-profile", profile)
    assert_sanitized_error(resp, 422, "validation_error")
    profile = {
        "revision": 1,
        "education": [],
        "experience": [],
        "skills": [{"fact_id": oversized, "name": "Python"}],
    }
    resp = put_json(client, "/career-profile", profile)
    assert_sanitized_error(resp, 422, "validation_error")
    assert service.calls == []


def test_cross_kind_duplicate_fact_ids_rejected() -> None:
    """The same fact ID in two different fact kinds is refused even though
    each collection is internally unique."""
    client, service, _identity, _guard = make_stack()
    profile = {
        "revision": 1,
        "education": [{"fact_id": "dup-1", "institution": "X"}],
        "experience": [{"fact_id": "dup-1", "role": "Y"}],
        "skills": [],
    }
    resp = put_json(client, "/career-profile", profile)
    assert_sanitized_error(resp, 422, "validation_error")
    profile = {
        "revision": 1,
        "education": [],
        "experience": [{"fact_id": "dup-2", "role": "Y"}],
        "skills": [{"fact_id": "dup-2", "name": "Python"}],
    }
    resp = put_json(client, "/career-profile", profile)
    assert_sanitized_error(resp, 422, "validation_error")
    assert service.calls == []
    # Unique IDs across kinds pass through.
    profile = {
        "revision": 1,
        "education": [{"fact_id": "edu-1", "institution": "X"}],
        "experience": [{"fact_id": "exp-1", "role": "Y"}],
        "skills": [{"fact_id": "skill-1", "name": "Python"}],
    }
    resp = put_json(client, "/career-profile", profile)
    assert resp.status_code == 200
    assert len(service.calls_named("put_profile")) == 1


def test_within_collection_duplicate_fact_ids_rejected() -> None:
    client, service, _identity, _guard = make_stack()
    profile = {
        "revision": 1,
        "education": [
            {"fact_id": "edu-1", "institution": "X"},
            {"fact_id": "edu-1", "institution": "Y"},
        ],
        "experience": [],
        "skills": [],
    }
    resp = put_json(client, "/career-profile", profile)
    assert_sanitized_error(resp, 422, "validation_error")
    assert service.calls == []


def test_confirmed_clear_combined_with_content_rejected() -> None:
    client, service, _identity, _guard = make_stack()
    profile = {"revision": 1, "confirmed_clear": True, "display_name": "Ada"}
    resp = put_json(client, "/career-profile", profile)
    assert_sanitized_error(resp, 422, "validation_error")
    assert service.calls == []
    # A bare confirmed clear passes through to the service.
    resp = put_json(client, "/career-profile", {"revision": 1, "confirmed_clear": True})
    assert resp.status_code == 200
    assert len(service.calls_named("put_profile")) == 1


def test_oversized_collections_and_strings_rejected() -> None:
    client, service, _identity, _guard = make_stack()
    cases = [
        ("put", "/career-profile", {"revision": 1, "summary": "x" * 5001}),
        (
            "put",
            "/career-profile",
            {"revision": 1, "skills": [{"fact_id": None, "name": "s" * 81}]},
        ),
        ("put", "/applications/1", {"revision": 1, "notes": "x" * 5001}),
        (
            "put",
            "/applications/1",
            {"revision": 1, "draft": {"revision": 1, "letter_template": "x" * 51}},
        ),
        (
            "post",
            "/applications",
            {"target_handle": 1, "basis": "x" * 8193},
        ),
    ]
    for method, path, payload in cases:
        resp = _mutate(client, method, path, payload)
        assert_sanitized_error(resp, 422, "validation_error"), (method, path)
    assert service.calls == []


# --- Service-boundary checks are mapped, not duplicated ------------------------------


def test_missing_document_acknowledgments_enforced_at_service_boundary() -> None:
    """The router does not pre-check missing-document acknowledgments: the
    request reaches the service, whose ApplicationError is mapped sanitized."""
    client, service, _identity, guard = make_stack()
    service.errors["transition_status"] = ApplicationError(
        "validation_error",
        "a missing document requires explicit acknowledgment before submission",  # type: ignore[arg-type]
    )
    payload = {
        "revision": 2,
        "to_status": "applied",
        "basis": "v1.fresh",
        "confirm_submit": True,
        "acknowledge_missing_cv": False,
        "acknowledge_missing_letter": False,
    }
    resp = post_json(client, "/applications/101/status", payload)
    assert_sanitized_error(resp, 422, "validation_error")
    # The service boundary was reached (the router did not reject first).
    assert len(service.calls_named("transition_status")) == 1
    assert len(guard.calls) == 1


def test_delete_confirm_precondition_enforced_at_service_boundary() -> None:
    client, service, _identity, _guard = make_stack()
    service.errors["delete_application"] = ApplicationError(
        "validation_error",
        "deletion requires explicit confirmation",  # type: ignore[arg-type]
    )
    resp = post_json(client, "/applications/101/delete", {"revision": 2, "confirm": False})
    assert_sanitized_error(resp, 422, "validation_error")
    assert len(service.calls_named("delete_application")) == 1


def test_invalid_transition_and_stale_basis_map_from_service() -> None:
    client, service, _identity, _guard = make_stack()
    service.errors["transition_status"] = ApplicationError(
        "invalid_transition",
        "a submitted application cannot return to preparing",  # type: ignore[arg-type]
    )
    resp = post_json(client, "/applications/101/status", {"revision": 2, "to_status": "preparing"})
    assert_sanitized_error(resp, 409, "invalid_transition")

    client, service, _identity, _guard = make_stack()
    service.errors["transition_status"] = ApplicationError(
        "stale_basis",
        "the basis no longer matches the current target",  # type: ignore[arg-type]
    )
    resp = post_json(
        client,
        "/applications/101/status",
        {"revision": 2, "to_status": "applied", "basis": "v1.old", "confirm_submit": True},
    )
    assert_sanitized_error(resp, 409, "stale_basis")


def test_absent_and_conflicting_records_map() -> None:
    client, service, _identity, _guard = make_stack()
    service.errors["get_application"] = ApplicationError(
        "not_found",
        "the application does not exist",  # type: ignore[arg-type]
    )
    assert_sanitized_error(client.get("/applications/777"), 404, "not_found")

    client, service, _identity, _guard = make_stack()
    service.errors["create_or_resume"] = ApplicationError(
        "conflict",
        "several records resolve to this target; choose explicitly",  # type: ignore[arg-type]
    )
    resp = post_json(client, "/applications", {"target_handle": 5006, "basis": "v1.x"})
    assert_sanitized_error(resp, 409, "conflict")

    client, service, _identity, _guard = make_stack()
    service.errors["create_or_resume"] = ApplicationError(
        "ambiguous_target",
        "the handle cannot be resolved unambiguously",  # type: ignore[arg-type]
    )
    resp = post_json(client, "/applications", {"target_handle": 5007, "basis": "v1.x"})
    assert_sanitized_error(resp, 409, "ambiguous_target")


def test_unavailable_and_writer_busy_map_to_503() -> None:
    client, service, _identity, _guard = make_stack()
    service.errors["list_applications"] = ApplicationError(
        "unavailable",
        "the catalog is temporarily unavailable",  # type: ignore[arg-type]
    )
    assert_sanitized_error(client.get("/applications"), 503, "unavailable")

    client, service, _identity, _guard = make_stack()
    service.errors["put_profile"] = ApplicationError(
        "writer_busy",
        "another catalog writer holds the database lock; retry shortly",  # type: ignore[arg-type]
    )
    resp = put_json(client, "/career-profile", {"revision": 1})
    assert_sanitized_error(resp, 503, "writer_busy")


# --- Guard failure statuses pass through ----------------------------------------------


def test_guard_status_codes_pass_through() -> None:
    """Guard rejections keep their status (403/413/415) with the normalized
    sanitized envelope and no-store."""
    for status, code in (
        (403, "cross_origin"),
        (413, "body_too_large"),
        (415, "unsupported_media_type"),
    ):
        client, service, _identity, guard = make_stack()
        guard.error = HTTPException(
            status_code=status, detail={"error": code, "message": "static guard refusal"}
        )
        resp = post_json(client, "/applications", {"target_handle": 1, "basis": "x"})
        assert_sanitized_error(resp, status, code)
        assert resp.json()["message"] == "static guard refusal"
        assert service.calls == []


def test_guard_double_type_matches_binder() -> None:
    """The binder accepts the guard double as the injectable callable (the
    same shape task 02's guard_application_mutation has)."""
    guard = GuardDouble()
    factory: ApplicationRouterFactory = bind_application_guard(guard)
    assert callable(factory)
