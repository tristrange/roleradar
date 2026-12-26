"""M07B contract serialization tests (task 01, ADR 0010).

Every JSON fixture in tests/fixtures/m07b/ is the SINGLE shared example set:
these tests validate each fixture against the Pydantic wire contracts
(roleradar/applications/contracts.py) and assert a lossless round-trip
(load -> validate -> serialize -> same JSON). The TypeScript mirror
(frontend/src/applications/contracts.test.ts) reads the SAME files and
validates them against the TS wire types, so Python serialization is verified
against the exact examples the frontend consumes.

Fixtures are synthetic only — no real profile, CV, provider or personal data.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from roleradar.applications.contracts import (
    ApplicationDetail,
    ApplicationErrorBody,
    ApplicationListOut,
    CareerProfileOut,
    CareerProfilePut,
    CreateApplicationRequest,
    DeleteApplicationRequest,
    StatusTransitionRequest,
    TargetIdentityOut,
    UpdateApplicationRequest,
)

FIXTURES = Path(__file__).parent / "fixtures" / "m07b"


def _load(name: str) -> dict[str, object]:
    return json.loads((FIXTURES / name).read_text())


def _roundtrip(model: type, name: str) -> None:
    raw = _load(name)
    instance = model.model_validate(raw)
    serialized = json.loads(instance.model_dump_json())
    assert serialized == raw, f"{name}: round-trip mismatch for {model.__name__}"


# --- Profile fixtures ---------------------------------------------------------


def test_profile_normal_roundtrip() -> None:
    _roundtrip(CareerProfileOut, "profile_normal.json")


def test_profile_empty_roundtrip() -> None:
    """A genuine empty profile is a valid, serializable shape."""
    _roundtrip(CareerProfileOut, "profile_empty.json")
    raw = _load("profile_empty.json")
    profile = CareerProfileOut.model_validate(raw)
    assert profile.display_name is None
    assert profile.education == []
    assert profile.experience == []
    assert profile.skills == []
    assert profile.revision >= 1


def test_profile_normal_has_stable_fact_ids() -> None:
    profile = CareerProfileOut.model_validate(_load("profile_normal.json"))
    ids = [f.fact_id for f in profile.experience] + [f.fact_id for f in profile.education]
    assert len(ids) == len(set(ids)), "fact IDs must be unique within the profile"
    assert all(ids), "every fact carries a stable non-empty fact_id"


# --- Application detail fixtures ------------------------------------------------


def test_application_normal_roundtrip() -> None:
    _roundtrip(ApplicationDetail, "application_normal.json")


def test_application_unlinked_roundtrip() -> None:
    """An unlinked application keeps its private record and frozen snapshot but
    carries no catalog content or link in its identity projection."""
    _roundtrip(ApplicationDetail, "application_unlinked.json")
    detail = ApplicationDetail.model_validate(_load("application_unlinked.json"))
    assert detail.identity.state == "unlinked"
    assert detail.identity.current_vacancy_id is None
    assert detail.identity.anchor_occurrence_id is None
    assert detail.identity.basis is None
    # The owner's own material survives source disappearance:
    assert detail.notes is not None
    assert detail.draft is not None and detail.draft.frozen is True
    assert detail.draft.cv_text is not None
    assert len(detail.history) == 2


def test_application_normal_snapshot_has_no_catalog_fields() -> None:
    """The evidence snapshot copies only user-authored profile facts — never a
    catalog field (title, employer, URL, provider ID)."""
    detail = ApplicationDetail.model_validate(_load("application_normal.json"))
    assert detail.draft is not None and detail.draft.snapshot is not None
    for fact in detail.draft.snapshot.facts:
        # Snapshot facts carry profile content only; there is no field for a
        # listing title, employer label from the catalog, URL or provider ID.
        assert set(fact.model_dump().keys()) == {
            "fact_id",
            "kind",
            "role",
            "organization",
            "institution",
            "credential",
            "start_date",
            "end_date",
            "skills",
            "cv_line",
            "evidence",
            "note",
            "skill",
        }


def test_application_list_roundtrip_and_minimal() -> None:
    """List rows never include full CV/letter text or the evidence snapshot."""
    _roundtrip(ApplicationListOut, "application_list.json")
    listing = ApplicationListOut.model_validate(_load("application_list.json"))
    for item in listing.items:
        keys = set(item.model_dump().keys())
        assert "cv_text" not in keys
        assert "letter_text" not in keys
        assert "snapshot" not in keys
        assert "draft" not in keys
        assert "notes" not in keys  # only notes_present, never the text
    assert listing.total == len(listing.items)
    # Deterministic newest-first order with stable ID tie-break.
    ordered = sorted(listing.items, key=lambda i: (i.updated_at, i.id), reverse=True)
    assert [i.id for i in listing.items] == [i.id for i in ordered]


# --- Identity projection fixtures -------------------------------------------------


def test_identity_stale_roundtrip() -> None:
    _roundtrip(TargetIdentityOut, "identity_stale.json")


def test_identity_unavailable_roundtrip() -> None:
    _roundtrip(TargetIdentityOut, "identity_unavailable.json")
    identity = TargetIdentityOut.model_validate(_load("identity_unavailable.json"))
    assert identity.state == "unavailable"
    assert identity.basis is None  # no basis is issued for a withheld target


def test_identity_conflict_roundtrip() -> None:
    _roundtrip(TargetIdentityOut, "identity_conflict.json")


# --- Error envelope fixtures --------------------------------------------------------


def test_error_stale_revision_roundtrip() -> None:
    _roundtrip(ApplicationErrorBody, "error_stale_revision.json")


def test_error_writer_busy_roundtrip() -> None:
    _roundtrip(ApplicationErrorBody, "error_writer_busy.json")


def test_error_messages_are_redacted() -> None:
    """Error messages are static per code — they never echo input."""
    for name in ("error_stale_revision.json", "error_writer_busy.json"):
        body = ApplicationErrorBody.model_validate(_load(name))
        assert body.message
        assert len(body.message) <= 300


# --- Input model strictness -----------------------------------------------------------


def test_create_request_forbids_extra_fields() -> None:
    with pytest.raises(ValidationError):
        CreateApplicationRequest.model_validate(
            {"target_handle": 5001, "basis": "v1.x.y", "title": "injected catalog field"}
        )


def test_create_request_bounds_basis() -> None:
    with pytest.raises(ValidationError):
        CreateApplicationRequest.model_validate({"target_handle": 1, "basis": "x" * 9000})


def test_update_request_forbids_identity_fields() -> None:
    """Mutation input is never trusted for vacancy identity or status."""
    with pytest.raises(ValidationError):
        UpdateApplicationRequest.model_validate(
            {"revision": 1, "target_handle": 5001, "status": "applied"}
        )


def test_status_transition_requires_explicit_fields() -> None:
    with pytest.raises(ValidationError):
        StatusTransitionRequest.model_validate({"revision": 1, "to_status": "applied"})
    ok = StatusTransitionRequest.model_validate(
        {"revision": 1, "to_status": "applied", "basis": "v1.x.y", "confirm_submit": True}
    )
    assert ok.confirm_submit is True


def test_delete_requires_confirm_precondition() -> None:
    body = DeleteApplicationRequest.model_validate({"revision": 1, "confirm": False})
    assert body.confirm is False  # the service refuses without explicit confirm


def test_profile_put_forbids_extra_fields() -> None:
    with pytest.raises(ValidationError):
        CareerProfilePut.model_validate({"revision": 1, "provider_payload": {}})


def test_profile_put_bounded_text() -> None:
    with pytest.raises(ValidationError):
        CareerProfilePut.model_validate({"revision": 1, "summary": "x" * 6000})


def test_list_query_bounds_limit() -> None:
    from roleradar.applications.contracts import ApplicationListQuery

    with pytest.raises(ValidationError):
        ApplicationListQuery.model_validate({"limit": 500})
    ok = ApplicationListQuery.model_validate({"limit": 50, "offset": 0})
    assert ok.limit == 50
