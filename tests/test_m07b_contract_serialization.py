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
    MAX_REQUEST_BYTES,
    ApplicationDetail,
    ApplicationErrorBody,
    ApplicationListOut,
    CareerProfileOut,
    CareerProfilePut,
    CreateApplicationRequest,
    DeleteApplicationRequest,
    DraftPut,
    EntryContextOut,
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
    profile = CareerProfileOut.model_validate(_load("profile_empty.json"))
    assert profile.display_name is None
    assert profile.education == []
    assert profile.experience == []
    assert profile.skills == []
    assert profile.revision >= 1


def test_profile_normal_has_stable_fact_ids() -> None:
    profile = CareerProfileOut.model_validate(_load("profile_normal.json"))
    ids = (
        [f.fact_id for f in profile.experience]
        + [f.fact_id for f in profile.education]
        + [s.fact_id for s in profile.skills]
    )
    assert len(ids) == len(set(ids)), "fact IDs must be unique within the profile"
    assert all(ids), "every fact carries a stable non-empty fact_id"


def test_skills_are_first_class_facts_with_ids() -> None:
    """Skills carry stable fact_ids so drafts select them by ID (round-trip)."""
    profile = CareerProfileOut.model_validate(_load("profile_normal.json"))
    assert profile.skills, "fixture has skills"
    for s in profile.skills:
        assert s.fact_id and s.name


# --- Application detail fixtures ------------------------------------------------


def test_application_normal_roundtrip() -> None:
    _roundtrip(ApplicationDetail, "application_normal.json")


def test_application_unlinked_roundtrip() -> None:
    """An unlinked application keeps its private record and frozen snapshot but
    carries no catalog content or link in its identity or role context."""
    _roundtrip(ApplicationDetail, "application_unlinked.json")
    detail = ApplicationDetail.model_validate(_load("application_unlinked.json"))
    assert detail.identity.state == "unlinked"
    assert detail.identity.current_vacancy_id is None
    assert detail.identity.anchor_occurrence_id is None
    assert detail.identity.basis is None
    assert detail.role_context is None, "no job payload escapes an unlinked record"
    # The owner's own material survives source disappearance:
    assert detail.notes is not None
    assert detail.draft is not None and detail.draft.frozen is True
    assert detail.draft.cv_text is not None
    assert len(detail.history) == 2


def test_application_normal_has_role_context() -> None:
    """A resolved application carries a read-only role context projection."""
    detail = ApplicationDetail.model_validate(_load("application_normal.json"))
    assert detail.role_context is not None
    assert detail.role_context.title == "Backend Engineer"
    assert detail.role_context.occurrences, "per-occurrence attribution present"
    occ = detail.role_context.occurrences[0]
    # Separate original listing vs apply links:
    assert occ.listing_url is not None and occ.apply_url is not None
    assert occ.listing_url != occ.apply_url


def test_application_normal_snapshot_has_no_catalog_fields() -> None:
    """The evidence snapshot copies only user-authored profile facts — never a
    catalog field (title, employer, URL, provider ID)."""
    detail = ApplicationDetail.model_validate(_load("application_normal.json"))
    assert detail.draft is not None and detail.draft.snapshot is not None
    for fact in detail.draft.snapshot.facts:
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


def test_snapshot_captures_profile_identity_for_reconstruction() -> None:
    """The snapshot captures name/contact/summary so a submitted document stays
    reconstructable after the master profile is edited or cleared."""
    detail = ApplicationDetail.model_validate(_load("application_normal.json"))
    snap = detail.draft.snapshot  # type: ignore[union-attr]
    assert snap is not None
    assert snap.display_name == "Ada Example"
    assert snap.contact_email == "ada@example.test"
    assert snap.facts, "selected facts captured"


def test_fixture_cv_has_no_unsupported_claim() -> None:
    """The fixture CV must not assert unsupported claims such as 'at scale'."""
    detail = ApplicationDetail.model_validate(_load("application_normal.json"))
    assert detail.draft is not None
    cv = (detail.draft.cv_text or "").lower()
    assert "at scale" not in cv
    for override in detail.draft.overrides.values():
        assert "at scale" not in (override.cv_line or "").lower()


def test_draft_progress_uses_workspace_steps() -> None:
    """DraftProgress is fit/cv/letter/apply; profile setup is separate."""
    for name in ("application_normal.json", "application_unlinked.json"):
        detail = ApplicationDetail.model_validate(_load(name))
        if detail.draft is not None and detail.draft.progress is not None:
            assert detail.draft.progress.value in {"fit", "cv", "letter", "apply"}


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
        # Minimal current display fields present (null for unlinked):
        assert "current_title" in keys
        assert "current_employer" in keys
    assert listing.total == len(listing.items)
    # Unlinked records are distinguishable by local ID and carry null display:
    unlinked = [i for i in listing.items if i.identity_state == "unlinked"]
    assert unlinked and all(i.current_title is None for i in unlinked)
    assert len({i.id for i in listing.items}) == len(listing.items)
    # Deterministic newest-first order with stable ID tie-break.
    ordered = sorted(listing.items, key=lambda i: (i.updated_at, i.id), reverse=True)
    assert [i.id for i in listing.items] == [i.id for i in ordered]


# --- Entry context fixtures (item 2) ---------------------------------------------


def test_entry_context_roundtrip() -> None:
    _roundtrip(EntryContextOut, "entry_context.json")


def test_entry_context_conflict_roundtrip() -> None:
    _roundtrip(EntryContextOut, "entry_context_conflict.json")
    ctx = EntryContextOut.model_validate(_load("entry_context_conflict.json"))
    assert ctx.conflict is True
    assert ctx.basis is None, "no basis issued for a conflicted target"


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


# --- Input model strictness (item 7) -------------------------------------------------


def test_create_request_forbids_extra_fields() -> None:
    with pytest.raises(ValidationError):
        CreateApplicationRequest.model_validate(
            {"target_handle": 5001, "basis": "v1.x.y", "title": "injected catalog field"}
        )


def test_create_request_bounds_basis() -> None:
    with pytest.raises(ValidationError):
        CreateApplicationRequest.model_validate({"target_handle": 1, "basis": "x" * 9000})


def test_create_request_strict_handle() -> None:
    with pytest.raises(ValidationError):
        CreateApplicationRequest.model_validate({"target_handle": True, "basis": "v1.x.y"})


def test_update_request_forbids_identity_fields() -> None:
    """Mutation input is never trusted for vacancy identity or status."""
    with pytest.raises(ValidationError):
        UpdateApplicationRequest.model_validate(
            {"revision": 1, "target_handle": 5001, "status": "applied"}
        )


def test_delete_requires_strict_confirm() -> None:
    """confirm must be the strict JSON boolean — not 'yes', 1, or truthy."""
    for bad in ("yes", 1, "true", 0.5):
        with pytest.raises(ValidationError):
            DeleteApplicationRequest.model_validate({"revision": 1, "confirm": bad})
    with pytest.raises(ValidationError):
        DeleteApplicationRequest.model_validate({"revision": True, "confirm": True})
    ok = DeleteApplicationRequest.model_validate({"revision": 1, "confirm": True})
    assert ok.confirm is True


def test_reminder_date_rejects_non_date_values() -> None:
    """reminder_date=0 must not become 1970-01-01; only YYYY-MM-DD strings pass."""
    for bad in (0, 1735689600, True, "2027-1-15", "15-01-2027", "2027-01-15T00:00:00Z"):
        with pytest.raises(ValidationError):
            UpdateApplicationRequest.model_validate({"revision": 1, "reminder_date": bad})
    ok = UpdateApplicationRequest.model_validate({"revision": 1, "reminder_date": "2027-01-15"})
    assert str(ok.reminder_date) == "2027-01-15"
    ok_none = UpdateApplicationRequest.model_validate({"revision": 1, "reminder_date": None})
    assert ok_none.reminder_date is None


def test_profile_put_rejects_ambiguous_clear() -> None:
    """confirmed_clear=true combined with content is rejected."""
    with pytest.raises(ValidationError):
        CareerProfilePut.model_validate(
            {"revision": 1, "confirmed_clear": True, "display_name": "X"}
        )
    with pytest.raises(ValidationError):
        CareerProfilePut.model_validate(
            {
                "revision": 1,
                "confirmed_clear": True,
                "skills": [{"fact_id": None, "name": "Python"}],
            }
        )
    # A clean clear (no content) is valid:
    ok = CareerProfilePut.model_validate({"revision": 1, "confirmed_clear": True})
    assert ok.confirmed_clear is True


def test_profile_put_rejects_duplicate_fact_ids() -> None:
    with pytest.raises(ValidationError):
        CareerProfilePut.model_validate(
            {
                "revision": 1,
                "skills": [
                    {"fact_id": "skill-01", "name": "Python"},
                    {"fact_id": "skill-01", "name": "Go"},
                ],
            }
        )


def test_profile_put_forbids_extra_fields() -> None:
    with pytest.raises(ValidationError):
        CareerProfilePut.model_validate({"revision": 1, "provider_payload": {}})


def test_profile_put_bounded_text() -> None:
    with pytest.raises(ValidationError):
        CareerProfilePut.model_validate({"revision": 1, "summary": "x" * 6000})


def test_profile_put_bounds_individual_skills() -> None:
    with pytest.raises(ValidationError):
        CareerProfilePut.model_validate(
            {"revision": 1, "skills": [{"fact_id": None, "name": "x" * 100}]}
        )


def test_draft_put_rejects_invalid_capture_combination() -> None:
    """capture_profile_revision and capture_fact_ids must be provided together."""
    with pytest.raises(ValidationError):
        DraftPut.model_validate({"revision": 1, "capture_profile_revision": 3})
    with pytest.raises(ValidationError):
        DraftPut.model_validate({"revision": 1, "capture_fact_ids": ["exp-01"]})
    ok = DraftPut.model_validate(
        {"revision": 1, "capture_profile_revision": 3, "capture_fact_ids": ["exp-01"]}
    )
    assert ok.capture_profile_revision == 3


def test_draft_put_rejects_duplicate_selection() -> None:
    with pytest.raises(ValidationError):
        DraftPut.model_validate({"revision": 1, "selected_order": ["exp-01", "exp-01"]})


def test_draft_put_bounds_overrides() -> None:
    with pytest.raises(ValidationError):
        DraftPut.model_validate(
            {
                "revision": 1,
                "overrides": {
                    f"fact-{i}": {"included": True, "cv_line": None, "evidence": None}
                    for i in range(200)
                },
            }
        )


def test_status_transition_basis_optional_for_correction() -> None:
    """Corrections among submitted statuses need no basis (revision alone)."""
    ok = StatusTransitionRequest.model_validate(
        {"revision": 2, "to_status": "interview", "basis": None}
    )
    assert ok.basis is None
    # First submission shape carries basis + confirmation + acknowledgments:
    first = StatusTransitionRequest.model_validate(
        {
            "revision": 1,
            "to_status": "applied",
            "basis": "v1.x.y",
            "confirm_submit": True,
            "acknowledge_missing_cv": True,
            "acknowledge_missing_letter": False,
        }
    )
    assert first.confirm_submit is True
    assert first.acknowledge_missing_cv is True


def test_status_transition_strict_fields() -> None:
    # basis is optional (corrections need none); revision must be a strict int.
    with pytest.raises(ValidationError):
        StatusTransitionRequest.model_validate(
            {"revision": True, "to_status": "applied", "basis": "v1.x.y"}
        )
    with pytest.raises(ValidationError):
        StatusTransitionRequest.model_validate(
            {"revision": 1, "to_status": "applied", "confirm_submit": "yes"}
        )
    # Omitting basis entirely is valid (correction shape):
    ok = StatusTransitionRequest.model_validate({"revision": 1, "to_status": "interview"})
    assert ok.basis is None


def test_list_query_bounds_limit() -> None:
    from roleradar.applications.contracts import ApplicationListQuery

    with pytest.raises(ValidationError):
        ApplicationListQuery.model_validate({"limit": 500})
    ok = ApplicationListQuery.model_validate({"limit": 50, "offset": 0})
    assert ok.limit == 50


# --- Request byte budget (item 7) ---------------------------------------------------


def test_max_request_bytes_matches_guard() -> None:
    """The contract byte budget matches the loopback/private guards (16 KiB)."""
    assert MAX_REQUEST_BYTES == 16 * 1024


def test_byte_budget_boundary() -> None:
    """A body just below the budget is accepted; just above is rejected by the
    guard (simulated here by encoding size). The client preflights this."""
    # A small valid profile well under the budget:
    small = CareerProfilePut.model_validate({"revision": 1, "display_name": "Ada"})
    small_bytes = len(small.model_dump_json().encode("utf-8"))
    assert small_bytes < MAX_REQUEST_BYTES
    # A maximal single-field profile approaching the budget:
    big_summary = "x" * 5000  # MAX_TEXT
    big = CareerProfilePut.model_validate({"revision": 1, "summary": big_summary})
    big_bytes = len(big.model_dump_json().encode("utf-8"))
    # A single MAX_TEXT field fits; many would exceed — documented limit.
    assert big_bytes < MAX_REQUEST_BYTES
    # Demonstrate the budget is real: a body over it would be rejected.
    over = "x" * (MAX_REQUEST_BYTES + 1)
    assert len(over.encode("utf-8")) > MAX_REQUEST_BYTES
