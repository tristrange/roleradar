"""M07B task-13 backend integration tests (ADR 0010; ADR 0004/0008/0009).

End-to-end verification of the ASSEMBLED backend — task 01 contracts + task 02
guards + task 04 identity + task 05 service + task 06 router — wired through
the REAL `create_app` factory (roleradar/api/app.py) and exercised over actual
HTTP routes against the disposable PostgreSQL pointed to by
ROLERADAR_TEST_DATABASE_URL. Synthetic data only; zero provider calls; no
hosted data is read or written.

Cross-branch fixes proven here:
- FIRST submission requires the exact application-bound target basis issued by
  the application detail read: wrong-kind creation bases, other applications'
  bases, and bases invalidated by membership/scope changes are all rejected
  with status, revision and history UNCHANGED (each negative case uses its own
  independent fresh preparing row so the repeat-status no-op cannot mask an
  invalid basis).
- Guard hardening: bodies are bounded WHILE streaming (absent Content-Length
  included), content types are matched exactly (never substring), duplicate or
  conflicting length/type headers are refused, route/query integers are
  digit-bounded before int() conversion, the list offset is capped, every
  response is no-store, and no error echoes input.
- The complete owner workflow over HTTP: entry context, create/resume, profile
  write/clear/conflict, evidence capture + selection in one PUT, documents,
  submit, corrections among submitted statuses, duplicate click, notes and
  reminder dates, source loss, erasure, alias, split, private exclusions,
  stale-revision concurrency, writer-busy, deletion, and JSON parity with the
  shared fixtures.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from roleradar.api.app import create_app
from roleradar.applications.contracts import MAX_REQUEST_BYTES
from roleradar.catalog.planner import OccKey, reject_pair
from roleradar.exclusion import PrivateExclusions
from roleradar.ingestion.lock import IngestionLock
from roleradar.models import SourceOccurrence, SourcePolicy, VacancyAlias
from tests.m07a_helpers import MC, UUID1, apply, make_sources, obs
from tests.test_m07b_identity import occurrence_id, vacancy_of
from tests.test_m07b_store_helpers import Clock

NOW = datetime(2026, 12, 23, 12, 0, 0, tzinfo=UTC)
LATER = datetime(2026, 12, 23, 14, 0, 0, tzinfo=UTC)
LOOPBACK_ORIGIN = "http://127.0.0.1:8000"
ORIGIN = {"Origin": LOOPBACK_ORIGIN}
JSON_HEADERS = {**ORIGIN, "Content-Type": "application/json"}

URL_A = "https://acme-careers.example.com/jobs/101"
URL_B = "https://acme-careers.example.com/jobs/102"
URL_SHARED = "https://acme-careers.example.com/jobs/103"

FIXTURE_KEYS = {
    "application": {
        "id",
        "revision",
        "status",
        "status_updated_at",
        "identity",
        "role_context",
        "notes",
        "reminder_date",
        "draft",
        "history",
        "created_at",
        "updated_at",
    },
    "identity": {
        "state",
        "target_handle",
        "current_vacancy_id",
        "anchor_occurrence_id",
        "reason",
        "basis",
    },
    "entry": {
        "handle",
        "state",
        "basis",
        "role_context",
        "reason",
        "resumable_application_id",
        "conflict",
    },
    "history_event": {"from_status", "to_status", "recorded_at"},
}


# --- helpers -----------------------------------------------------------------


def make_client(
    session_factory: sessionmaker,
    sources=None,
    *,
    exclusions: PrivateExclusions | None = None,
    clock: Clock | None = None,
) -> tuple[TestClient, Clock]:
    """The REAL app factory with the M07B workspace wired (task 13)."""
    clock = clock or Clock(NOW)
    app = create_app(
        session_factory,
        sources if sources is not None else make_sources(),
        now=clock,
        exclusions=exclusions,
    )
    return TestClient(app, base_url=LOOPBACK_ORIGIN), clock


def seed_role(
    session_factory: sessionmaker,
    external_id: str,
    *,
    source: str = "freehire",
    title: str = "Backend Engineer",
    listing_url: str = URL_A,
    when: datetime = NOW,
) -> tuple[int, int]:
    """Seed one retained single-occurrence role; return (occurrence_id, handle)."""
    apply(
        session_factory,
        source,
        [
            obs(
                external_id,
                title,
                listing_url=listing_url,
                apply_url=listing_url.replace("/jobs/", "/apply/"),
                employer_label="Example ApS",
                location_text="Copenhagen",
            )
        ],
        when=when,
    )
    occ_id = occurrence_id(session_factory, source, external_id)
    return occ_id, vacancy_of(session_factory, source, external_id)


def get_entry(client: TestClient, handle: int) -> dict[str, Any]:
    resp = client.get(f"/applications/entry/{handle}")
    assert resp.status_code == 200, resp.text
    assert "no-store" in resp.headers.get("cache-control", "")
    return resp.json()


def create_via_http(client: TestClient, handle: int) -> dict[str, Any]:
    """Entry context + POST /applications with the entry creation basis."""
    entry = get_entry(client, handle)
    assert entry["state"] == "resolved", entry
    assert entry["basis"]
    resp = client.post(
        "/applications",
        json={"target_handle": handle, "basis": entry["basis"]},
        headers=JSON_HEADERS,
    )
    assert resp.status_code == 200, resp.text
    assert "no-store" in resp.headers.get("cache-control", "")
    return resp.json()


def get_detail(client: TestClient, app_id: int) -> dict[str, Any]:
    resp = client.get(f"/applications/{app_id}")
    assert resp.status_code == 200, resp.text
    return resp.json()


def put_draft(
    client: TestClient, app_id: int, revision: int, draft: dict[str, Any]
) -> dict[str, Any]:
    resp = client.put(
        f"/applications/{app_id}",
        json={"revision": revision, "draft": {"revision": revision, **draft}},
        headers=JSON_HEADERS,
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def post_status(client: TestClient, app_id: int, payload: dict[str, Any]) -> Any:
    return client.post(f"/applications/{app_id}/status", json=payload, headers=JSON_HEADERS)


def submit_payload(revision: int, basis: str | None, **extra: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "revision": revision,
        "to_status": "applied",
        "confirm_submit": True,
        "basis": basis,
    }
    payload.update(extra)
    return payload


def fresh_preparing(
    client: TestClient,
    session_factory: sessionmaker,
    external_id: str,
    *,
    listing_url: str = URL_A,
    with_documents: bool = True,
) -> dict[str, Any]:
    """An INDEPENDENT fresh preparing row for one negative case: seed a new
    role, create the application over HTTP, optionally save nonblank documents,
    and return the ids plus the current detail basis."""
    _occ_id, handle = seed_role(session_factory, external_id, listing_url=listing_url)
    created = create_via_http(client, handle)
    app_id = created["id"]
    revision = created["revision"]
    if with_documents:
        updated = put_draft(
            client,
            app_id,
            revision,
            {"cv_text": "Synthetic CV text — owner authored.", "letter_text": "Synthetic letter."},
        )
        revision = updated["revision"]
    detail = get_detail(client, app_id)
    return {
        "app_id": app_id,
        "handle": handle,
        "revision": detail["revision"],
        "basis": detail["identity"]["basis"],
        "entry_basis": get_entry(client, handle)["basis"],
    }


def state_of(client: TestClient, app_id: int) -> tuple[str, int, int]:
    """(status, revision, history length) — the unchanged-on-failure triple."""
    detail = get_detail(client, app_id)
    return detail["status"], detail["revision"], len(detail["history"])


def put_profile(client: TestClient, payload: dict[str, Any]) -> Any:
    return client.put("/career-profile", json=payload, headers=JSON_HEADERS)


def profile_with_facts_payload(revision: int) -> dict[str, Any]:
    return {
        "revision": revision,
        "display_name": "Ada Example",
        "contact_email": "ada@example.test",
        "summary": "Synthetic summary.",
        "experience": [
            {
                "fact_id": None,
                "role": "Backend Engineer",
                "organization": "Example ApS",
                "start_date": "2019-08-01",
                "end_date": "2023-12-31",
                "skills": ["Python"],
                "cv_line": "Built Python services.",
                "evidence": "Shipped and operated them.",
            }
        ],
        "skills": [{"fact_id": None, "name": "Python"}],
    }


# --- 1. the complete workflow over real HTTP ----------------------------------


def test_full_workflow_over_http(session_factory) -> None:
    client, _clock = make_client(session_factory)
    occ_id, handle = seed_role(session_factory, "fh-w1")

    # Entry context: resolved, fresh creation basis, role context, no-store.
    entry = get_entry(client, handle)
    assert entry["state"] == "resolved"
    assert set(entry.keys()) == FIXTURE_KEYS["entry"]
    assert entry["role_context"]["title"] == "Backend Engineer"
    assert entry["role_context"]["employer_label"] == "Example ApS"
    assert entry["resumable_application_id"] is None
    assert entry["conflict"] is False

    # Create with the entry basis; the empty draft row is auto-created.
    created = create_via_http(client, handle)
    app_id = created["id"]
    assert created["status"] == "preparing"
    assert created["revision"] == 1
    assert set(created.keys()) == FIXTURE_KEYS["application"]
    assert set(created["identity"].keys()) == FIXTURE_KEYS["identity"]
    assert created["draft"] is not None
    assert created["draft"]["snapshot"] is None
    assert len(created["history"]) == 1
    assert set(created["history"][0].keys()) == FIXTURE_KEYS["history_event"]
    assert created["history"][0]["to_status"] == "preparing"

    # Create-or-resume: the same target resumes the SAME record, unchanged.
    resumed = create_via_http(client, handle)
    assert resumed["id"] == app_id
    assert resumed["revision"] == 1

    # Profile write assigns stable fact IDs.
    resp = put_profile(client, profile_with_facts_payload(1))
    assert resp.status_code == 200, resp.text
    profile = resp.json()
    assert profile["revision"] == 2
    exp_id = profile["experience"][0]["fact_id"]
    skill_id = profile["skills"][0]["fact_id"]
    assert exp_id and skill_id

    # Selection plus capture in ONE PUT: snapshot + selected order atomically.
    updated = put_draft(
        client,
        app_id,
        1,
        {
            "capture_profile_revision": 2,
            "capture_fact_ids": [exp_id, skill_id],
            "selected_order": [exp_id, skill_id],
        },
    )
    assert updated["revision"] == 2
    draft = updated["draft"]
    assert draft["snapshot"] is not None
    assert draft["snapshot"]["profile_revision"] == 2
    assert draft["snapshot"]["display_name"] == "Ada Example"
    assert [f["fact_id"] for f in draft["snapshot"]["facts"]] == [exp_id, skill_id]
    assert draft["selected_order"] == [exp_id, skill_id]

    # Save nonblank documents.
    updated = put_draft(
        client,
        app_id,
        2,
        {"cv_text": "Synthetic CV text — owner authored.", "letter_text": "Synthetic letter."},
    )
    assert updated["revision"] == 3
    assert updated["draft"]["cv_text"] == "Synthetic CV text — owner authored."

    # Detail issues the application-bound TARGET basis for first submission.
    detail = get_detail(client, app_id)
    assert detail["identity"]["state"] == "resolved"
    target_basis = detail["identity"]["basis"]
    assert target_basis and target_basis != entry["basis"]
    assert detail["role_context"]["title"] == "Backend Engineer"

    # First submission with the detail basis: recorded atomically with history.
    resp = post_status(client, app_id, submit_payload(3, target_basis))
    assert resp.status_code == 200, resp.text
    submitted = resp.json()
    assert submitted["status"] == "applied"
    assert submitted["revision"] == 4
    assert len(submitted["history"]) == 2
    assert submitted["history"][-1]["from_status"] == "preparing"
    assert submitted["history"][-1]["to_status"] == "applied"
    assert submitted["draft"]["frozen"] is True

    # Correction among submitted statuses uses the revision ALONE (no basis).
    resp = post_status(client, app_id, {"revision": 4, "to_status": "interview", "basis": None})
    assert resp.status_code == 200, resp.text
    corrected = resp.json()
    assert corrected["status"] == "interview"
    assert len(corrected["history"]) == 3

    # Duplicate click: repeat of the current status is a no-op, no new event.
    resp = post_status(client, app_id, {"revision": 5, "to_status": "interview"})
    assert resp.status_code == 200, resp.text
    repeated = resp.json()
    assert repeated["status"] == "interview"
    assert repeated["revision"] == 5
    assert len(repeated["history"]) == 3

    # Notes and reminder date stay editable in a submitted status.
    resp = client.put(
        f"/applications/{app_id}",
        json={"revision": 5, "notes": "Synthetic note.", "reminder_date": "2027-01-15"},
        headers=JSON_HEADERS,
    )
    assert resp.status_code == 200, resp.text
    noted = resp.json()
    assert noted["notes"] == "Synthetic note."
    assert noted["reminder_date"] == "2027-01-15"
    assert noted["status"] == "interview"
    revision = noted["revision"]

    # The submitted snapshot is frozen: draft edits are refused.
    resp = client.put(
        f"/applications/{app_id}",
        json={"revision": revision, "draft": {"revision": revision, "cv_text": "rewrite"}},
        headers=JSON_HEADERS,
    )
    assert resp.status_code == 422, resp.text
    assert resp.json()["error"] == "validation_error"

    # Any return to preparing is refused.
    resp = post_status(client, app_id, {"revision": revision, "to_status": "preparing"})
    assert resp.status_code == 409, resp.text
    assert resp.json()["error"] == "invalid_transition"

    # List projection: minimal nullable title/employer, counts, no draft text.
    resp = client.get("/applications")
    assert resp.status_code == 200, resp.text
    listing = resp.json()
    assert listing["total"] == 1
    item = listing["items"][0]
    assert item["id"] == app_id
    assert item["current_title"] == "Backend Engineer"
    assert item["current_employer"] == "Example ApS"
    assert item["identity_state"] == "resolved"
    assert listing["counts"].get("interview") == 1
    assert "cv_text" not in json.dumps(listing)
    assert "Synthetic note" not in json.dumps(listing)

    # Deletion behind strict confirm + revision; the record is gone.
    resp = client.post(
        f"/applications/{app_id}/delete",
        json={"revision": revision, "confirm": True},
        headers=JSON_HEADERS,
    )
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"deleted": True, "id": app_id}
    resp = client.get(f"/applications/{app_id}")
    assert resp.status_code == 404
    assert resp.json()["error"] == "not_found"
    # The catalog is untouched by the deletion.
    with session_factory() as session:
        assert session.get(SourceOccurrence, occ_id) is not None


def test_profile_conflict_clear_and_snapshot_survival(session_factory) -> None:
    client, _clock = make_client(session_factory)
    _occ_id, handle = seed_role(session_factory, "fh-w2", listing_url=URL_B)
    created = create_via_http(client, handle)
    app_id = created["id"]

    resp = put_profile(client, profile_with_facts_payload(1))
    assert resp.status_code == 200, resp.text
    profile = resp.json()
    exp_id = profile["experience"][0]["fact_id"]

    # Stale profile revision conflicts and changes nothing.
    resp = put_profile(client, profile_with_facts_payload(1))
    assert resp.status_code == 409, resp.text
    assert resp.json()["error"] == "stale_revision"

    # Capture the fact into the draft snapshot.
    updated = put_draft(
        client,
        app_id,
        1,
        {
            "capture_profile_revision": 2,
            "capture_fact_ids": [exp_id],
            "selected_order": [exp_id],
            "cv_text": "Synthetic CV text.",
            "letter_text": "Synthetic letter.",
        },
    )
    assert updated["draft"]["snapshot"] is not None

    # A populated profile cannot be emptied without the explicit clear.
    resp = put_profile(client, {"revision": 2})
    assert resp.status_code == 422, resp.text
    assert resp.json()["error"] == "validation_error"

    # Submit, then clear the profile: the submitted document survives intact.
    detail = get_detail(client, app_id)
    resp = post_status(
        client, app_id, submit_payload(detail["revision"], detail["identity"]["basis"])
    )
    assert resp.status_code == 200, resp.text
    resp = put_profile(client, {"revision": 2, "confirmed_clear": True})
    assert resp.status_code == 200, resp.text
    cleared = resp.json()
    assert cleared["display_name"] is None
    assert cleared["cleared_at"] is not None

    detail = get_detail(client, app_id)
    assert detail["status"] == "applied"
    assert detail["draft"]["frozen"] is True
    assert detail["draft"]["cv_text"] == "Synthetic CV text."
    assert detail["draft"]["snapshot"]["display_name"] == "Ada Example"

    # Clear combined with content is structurally rejected.
    resp = put_profile(client, {"revision": 3, "confirmed_clear": True, "display_name": "X"})
    assert resp.status_code == 422, resp.text


# --- 2. first-submission basis rejections (independent fresh rows) -------------


def test_submit_rejects_wrong_kind_creation_basis(session_factory) -> None:
    client, _clock = make_client(session_factory)
    case = fresh_preparing(client, session_factory, "fh-b1", listing_url=URL_A)
    before = state_of(client, case["app_id"])

    # The ENTRY (creation-kind) basis is not a first-submission basis.
    resp = post_status(
        client, case["app_id"], submit_payload(case["revision"], case["entry_basis"])
    )
    assert resp.status_code == 409, resp.text
    body = resp.json()
    assert body["error"] == "stale_basis"
    # Neither the raw token nor any private text appears in the diagnostics.
    assert case["entry_basis"] not in json.dumps(body)
    assert case["basis"] not in json.dumps(body)
    assert "Synthetic" not in json.dumps(body)
    assert state_of(client, case["app_id"]) == before


def test_submit_rejects_other_application_basis(session_factory) -> None:
    client, _clock = make_client(session_factory)
    case_a = fresh_preparing(client, session_factory, "fh-b2", listing_url=URL_A)
    case_b = fresh_preparing(client, session_factory, "fh-b3", listing_url=URL_B)
    before_a = state_of(client, case_a["app_id"])
    before_b = state_of(client, case_b["app_id"])

    # Application B's target basis presented for application A.
    resp = post_status(
        client, case_a["app_id"], submit_payload(case_a["revision"], case_b["basis"])
    )
    assert resp.status_code == 409, resp.text
    assert resp.json()["error"] == "stale_basis"
    assert case_b["basis"] not in json.dumps(resp.json())
    assert state_of(client, case_a["app_id"]) == before_a
    assert state_of(client, case_b["app_id"]) == before_b


def test_submit_rejects_garbage_and_missing_basis(session_factory) -> None:
    client, _clock = make_client(session_factory)
    case = fresh_preparing(client, session_factory, "fh-b4", listing_url=URL_A)
    before = state_of(client, case["app_id"])

    resp = post_status(client, case["app_id"], submit_payload(case["revision"], "SECRET-INPUT-123"))
    assert resp.status_code == 409, resp.text
    assert resp.json()["error"] == "stale_basis"
    assert "SECRET-INPUT-123" not in json.dumps(resp.json())
    assert state_of(client, case["app_id"]) == before

    # No basis at all.
    resp = post_status(client, case["app_id"], submit_payload(case["revision"], None))
    assert resp.status_code == 409, resp.text
    assert resp.json()["error"] == "stale_basis"
    assert state_of(client, case["app_id"]) == before


def test_submit_rejects_membership_change_after_issue(session_factory) -> None:
    client, _clock = make_client(session_factory)
    case = fresh_preparing(client, session_factory, "fh-b5", listing_url=URL_SHARED)
    before = state_of(client, case["app_id"])

    # A second occurrence joins the same posting group after the basis was
    # issued: the member set bound into the basis no longer matches.
    apply(
        session_factory,
        "jobicy",
        [obs("jc-b5", "Backend Engineer", listing_url=URL_SHARED)],
        when=NOW,
    )
    with session_factory() as session:
        fh = session.get(SourceOccurrence, occurrence_id(session_factory, "freehire", "fh-b5"))
        jc = session.get(SourceOccurrence, occurrence_id(session_factory, "jobicy", "jc-b5"))
        assert fh.vacancy_id == jc.vacancy_id

    resp = post_status(client, case["app_id"], submit_payload(case["revision"], case["basis"]))
    assert resp.status_code == 409, resp.text
    assert resp.json()["error"] in ("stale_basis", "stale_target")
    assert state_of(client, case["app_id"]) == before

    # A fresh detail read re-issues a basis that validates.
    detail = get_detail(client, case["app_id"])
    resp = post_status(
        client, case["app_id"], submit_payload(detail["revision"], detail["identity"]["basis"])
    )
    assert resp.status_code == 200, resp.text


def test_submit_rejects_scope_change_after_issue(session_factory) -> None:
    client, _clock = make_client(session_factory)
    case = fresh_preparing(client, session_factory, "fh-b6", listing_url=URL_A)
    before = state_of(client, case["app_id"])

    # The retention scope changes (a source becomes restricted) after issuance.
    with session_factory() as session:
        session.add(
            SourcePolicy(source_key="ashby-teton", policy={"remove_expired": True}, updated_at=NOW)
        )
        session.commit()

    resp = post_status(client, case["app_id"], submit_payload(case["revision"], case["basis"]))
    assert resp.status_code == 409, resp.text
    assert resp.json()["error"] == "stale_basis"
    assert state_of(client, case["app_id"]) == before


def test_submit_requires_document_acknowledgments(session_factory) -> None:
    client, _clock = make_client(session_factory)
    # Fresh preparing row with NO documents saved.
    case = fresh_preparing(
        client, session_factory, "fh-b7", listing_url=URL_A, with_documents=False
    )
    before = state_of(client, case["app_id"])

    resp = post_status(client, case["app_id"], submit_payload(case["revision"], case["basis"]))
    assert resp.status_code == 409, resp.text
    assert resp.json()["error"] == "invalid_transition"
    assert state_of(client, case["app_id"]) == before

    # Explicit acknowledgment of both missing documents allows the submission.
    resp = post_status(
        client,
        case["app_id"],
        submit_payload(
            case["revision"],
            case["basis"],
            acknowledge_missing_cv=True,
            acknowledge_missing_letter=True,
        ),
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "applied"


def test_submit_rejects_stale_letter(session_factory) -> None:
    client, _clock = make_client(session_factory)
    _occ_id, handle = seed_role(session_factory, "fh-b8", listing_url=URL_A)
    created = create_via_http(client, handle)
    app_id = created["id"]

    resp = put_profile(client, profile_with_facts_payload(1))
    profile = resp.json()
    exp_id = profile["experience"][0]["fact_id"]
    skill_id = profile["skills"][0]["fact_id"]

    # Capture BOTH facts, select only the experience, and save a letter.
    updated = put_draft(
        client,
        app_id,
        1,
        {
            "capture_profile_revision": 2,
            "capture_fact_ids": [exp_id, skill_id],
            "selected_order": [exp_id],
            "cv_text": "Synthetic CV text.",
            "letter_text": "Synthetic letter.",
        },
    )
    assert updated["draft"]["letter_stale"] is False
    revision = updated["revision"]

    # A real selection change (add the skill) makes the saved letter stale.
    updated = put_draft(client, app_id, revision, {"selected_order": [exp_id, skill_id]})
    assert updated["draft"]["letter_stale"] is True
    revision = updated["revision"]
    before = state_of(client, app_id)

    detail = get_detail(client, app_id)
    resp = post_status(client, app_id, submit_payload(revision, detail["identity"]["basis"]))
    assert resp.status_code == 409, resp.text
    assert resp.json()["error"] == "invalid_transition"
    assert "stale" in resp.json()["message"]
    assert state_of(client, app_id) == before

    # Deliberate keep (re-save the same letter text) resolves the staleness.
    updated = put_draft(client, app_id, revision, {"letter_text": "Synthetic letter."})
    assert updated["draft"]["letter_stale"] is False
    detail = get_detail(client, app_id)
    resp = post_status(
        client, app_id, submit_payload(detail["revision"], detail["identity"]["basis"])
    )
    assert resp.status_code == 200, resp.text


def test_selected_order_must_be_within_snapshot(session_factory) -> None:
    client, _clock = make_client(session_factory)
    _occ_id, handle = seed_role(session_factory, "fh-b9", listing_url=URL_A)
    created = create_via_http(client, handle)
    app_id = created["id"]
    resp = put_profile(client, profile_with_facts_payload(1))
    profile = resp.json()
    exp_id = profile["experience"][0]["fact_id"]
    skill_id = profile["skills"][0]["fact_id"]

    # Capture ONLY the experience fact...
    updated = put_draft(
        client,
        app_id,
        1,
        {"capture_profile_revision": 2, "capture_fact_ids": [exp_id], "selected_order": [exp_id]},
    )
    revision = updated["revision"]
    before = state_of(client, app_id)

    # ...then select a fact that is NOT in the captured snapshot.
    resp = client.put(
        f"/applications/{app_id}",
        json={
            "revision": revision,
            "draft": {"revision": revision, "selected_order": [exp_id, skill_id]},
        },
        headers=JSON_HEADERS,
    )
    assert resp.status_code == 422, resp.text
    assert resp.json()["error"] == "validation_error"
    assert state_of(client, app_id) == before


def test_correction_after_source_loss_needs_no_basis(session_factory) -> None:
    client, _clock = make_client(session_factory)
    case = fresh_preparing(client, session_factory, "fh-b10", listing_url=URL_B)

    # Submit successfully first (fresh row, valid application-bound basis).
    resp = post_status(client, case["app_id"], submit_payload(case["revision"], case["basis"]))
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "applied"

    # Required erasure removes the captured occurrence; the FK clears the
    # pointer in the same transaction without losing the owner's record.
    with session_factory() as session:
        occ = session.get(SourceOccurrence, occurrence_id(session_factory, "freehire", "fh-b10"))
        session.delete(occ)
        session.commit()

    detail = get_detail(client, case["app_id"])
    assert detail["identity"]["state"] == "unlinked"
    assert detail["identity"]["basis"] is None
    assert detail["role_context"] is None
    payload = json.dumps(detail)
    assert "Backend Engineer" not in payload
    assert "http" not in payload
    assert detail["draft"]["cv_text"] == "Synthetic CV text — owner authored."

    # Correction among submitted statuses uses the revision ALONE — possible
    # after source loss, with no fake basis and no automatic re-link.
    resp = post_status(
        client,
        case["app_id"],
        {"revision": detail["revision"], "to_status": "rejected", "basis": None},
    )
    assert resp.status_code == 200, resp.text
    corrected = resp.json()
    assert corrected["status"] == "rejected"
    assert len(corrected["history"]) == len(detail["history"]) + 1
    assert corrected["identity"]["state"] == "unlinked"


# --- 3. guards and boundaries over real HTTP -----------------------------------


def test_mutation_guards_root_and_nested(session_factory) -> None:
    client, _clock = make_client(session_factory)
    case = fresh_preparing(client, session_factory, "fh-g1", listing_url=URL_A)
    payload = {"revision": case["revision"], "notes": "x"}
    evil = {"Origin": "http://evil.example.com", "Content-Type": "application/json"}

    # Cross-origin on the nested mutation route.
    resp = client.put(f"/applications/{case['app_id']}", json=payload, headers=evil)
    assert resp.status_code == 403, resp.text
    assert resp.json()["error"] == "cross_origin"
    assert "no-store" in resp.headers.get("cache-control", "")

    # Cross-origin on the root creation route.
    resp = client.post(
        "/applications",
        json={"target_handle": case["handle"], "basis": case["entry_basis"]},
        headers=evil,
    )
    assert resp.status_code == 403, resp.text

    # Non-loopback Host.
    resp = client.post(
        "/applications",
        json={"target_handle": case["handle"], "basis": case["entry_basis"]},
        headers={"Host": "evil.example.com", **evil},
    )
    assert resp.status_code == 403, resp.text
    assert resp.json()["error"] == "non_loopback_host"

    # Status, delete and profile routes are guarded too.
    resp = client.post(
        f"/applications/{case['app_id']}/status",
        json=submit_payload(case["revision"], case["basis"]),
        headers=evil,
    )
    assert resp.status_code == 403, resp.text
    resp = client.post(
        f"/applications/{case['app_id']}/delete",
        json={"revision": case["revision"], "confirm": True},
        headers=evil,
    )
    assert resp.status_code == 403, resp.text
    resp = client.put("/career-profile", json={"revision": 1}, headers=evil)
    assert resp.status_code == 403, resp.text

    # Nothing was written by any rejected request.
    assert state_of(client, case["app_id"]) == ("preparing", case["revision"], 1)
    with session_factory() as session:
        count = session.execute(text("SELECT count(*) FROM applications")).scalar_one()
        assert count == 1


def test_oversized_body_rejected_without_writes(session_factory) -> None:
    client, _clock = make_client(session_factory)
    _occ_id, handle = seed_role(session_factory, "fh-g2", listing_url=URL_A)
    entry = get_entry(client, handle)
    big_note = "a" * (MAX_REQUEST_BYTES + 1)

    # Declared oversized body (Content-Length over the cap).
    resp = client.post(
        "/applications",
        json={"target_handle": handle, "basis": entry["basis"], "notes": big_note},
        headers=JSON_HEADERS,
    )
    assert resp.status_code == 413, resp.text
    assert resp.json()["error"] == "body_too_large"
    assert "no-store" in resp.headers.get("cache-control", "")
    assert big_note[:50] not in resp.text

    # No application row was created by the rejected request.
    with session_factory() as session:
        count = session.execute(text("SELECT count(*) FROM applications")).scalar_one()
        assert count == 0


def test_malformed_requests_are_safe_and_write_nothing(session_factory) -> None:
    client, _clock = make_client(session_factory)
    _occ_id, handle = seed_role(session_factory, "fh-g3", listing_url=URL_A)
    entry = get_entry(client, handle)
    secret = "SECRET-LEAK-CHECK-987"
    good = json.dumps({"target_handle": handle, "basis": entry["basis"]}).encode()

    # Wrong content types (substring lookalikes included).
    for ct in ("text/plain", "application/jsonp", "text/application/json", "application/jsonx"):
        resp = client.post("/applications", content=good, headers={**ORIGIN, "Content-Type": ct})
        assert resp.status_code == 415, (ct, resp.text)
        assert resp.json()["error"] == "unsupported_media_type"

    # Invalid JSON body: sanitized 422, no echo.
    resp = client.post(
        "/applications",
        content=b'{"target_handle": "' + secret.encode() + b'"',
        headers=JSON_HEADERS,
    )
    assert resp.status_code == 422, resp.text
    assert secret not in resp.text

    # Schema-invalid body carrying a secret: sanitized, no echo, no write.
    resp = client.post(
        "/applications",
        json={"target_handle": handle, "basis": entry["basis"], "notes": secret, "extra": 1},
        headers=JSON_HEADERS,
    )
    assert resp.status_code == 422, resp.text
    assert secret not in resp.text
    assert "extra" not in resp.text

    # Strict booleans: "yes" is not true.
    resp = client.post(
        "/applications/1/delete", json={"revision": 1, "confirm": "yes"}, headers=JSON_HEADERS
    )
    assert resp.status_code == 422, resp.text

    # reminder_date=0 never becomes 1970-01-01.
    case = fresh_preparing(client, session_factory, "fh-g3b", listing_url=URL_B)
    resp = client.put(
        f"/applications/{case['app_id']}",
        json={"revision": case["revision"], "reminder_date": 0},
        headers=JSON_HEADERS,
    )
    assert resp.status_code == 422, resp.text

    # No writes from any rejected request (only the fresh_preparing row exists).
    with session_factory() as session:
        count = session.execute(text("SELECT count(*) FROM applications")).scalar_one()
        assert count == 1


def test_route_id_and_query_bounds(session_factory) -> None:
    client, _clock = make_client(session_factory)
    _occ_id, handle = seed_role(session_factory, "fh-g4", listing_url=URL_A)
    create_via_http(client, handle)

    # Digit strings beyond the int-conversion bound answer 422, never a 500.
    huge = "9" * 5000
    resp = client.get(f"/applications/{huge}")
    assert resp.status_code == 422, resp.text
    assert resp.json()["error"] == "validation_error"
    resp = client.get(f"/applications/entry/{huge}")
    assert resp.status_code == 422, resp.text

    # Non-numeric, signed, zero route IDs are refused sanely.
    for raw in ("abc", "+1", "-1", "0", "1.5"):
        resp = client.get(f"/applications/{raw}")
        assert resp.status_code == 422, (raw, resp.status_code, resp.text)

    # Query integers: huge digit strings, out-of-range, duplicates, unknown keys.
    resp = client.get(f"/applications?offset={huge}")
    assert resp.status_code == 422, resp.text
    resp = client.get("/applications?offset=1000001")
    assert resp.status_code == 422, resp.text
    resp = client.get("/applications?offset=999999")
    assert resp.status_code == 200, resp.text
    resp = client.get("/applications?limit=51")
    assert resp.status_code == 422, resp.text
    resp = client.get("/applications?limit=0")
    assert resp.status_code == 422, resp.text
    resp = client.get("/applications?limit=1&limit=2")
    assert resp.status_code == 422, resp.text
    resp = client.get("/applications?unknown=1")
    assert resp.status_code == 422, resp.text
    resp = client.get("/applications?status=bogus")
    assert resp.status_code == 422, resp.text
    resp = client.get("/applications?offset=-1")
    assert resp.status_code == 422, resp.text


def test_no_store_on_success_and_error_paths(session_factory) -> None:
    client, _clock = make_client(session_factory)
    case = fresh_preparing(client, session_factory, "fh-g5", listing_url=URL_A)

    responses = (
        client.get("/applications"),
        client.get(f"/applications/{case['app_id']}"),
        client.get(f"/applications/entry/{case['handle']}"),
        client.get("/career-profile"),
        client.get("/applications/999999"),
        client.get("/applications?limit=99"),
        client.post(
            "/applications",
            json={"target_handle": case["handle"], "basis": "bogus"},
            headers=JSON_HEADERS,
        ),
        client.put(
            f"/applications/{case['app_id']}",
            json={"revision": 999, "notes": "x"},
            headers=JSON_HEADERS,
        ),
    )
    for resp in responses:
        assert "no-store" in resp.headers.get("cache-control", ""), resp.request.url
        assert resp.headers.get("pragma") == "no-cache", resp.request.url


def test_stale_revision_concurrency_and_cross_record_isolation(session_factory) -> None:
    client, _clock = make_client(session_factory)
    case_a = fresh_preparing(client, session_factory, "fh-c1", listing_url=URL_A)
    case_b = fresh_preparing(client, session_factory, "fh-c2", listing_url=URL_B)

    # Two writers hold the same revision; the first write wins, the second
    # stale write changes nothing.
    resp = client.put(
        f"/applications/{case_a['app_id']}",
        json={"revision": case_a["revision"], "notes": "first write"},
        headers=JSON_HEADERS,
    )
    assert resp.status_code == 200, resp.text
    resp = client.put(
        f"/applications/{case_a['app_id']}",
        json={"revision": case_a["revision"], "notes": "stale write"},
        headers=JSON_HEADERS,
    )
    assert resp.status_code == 409, resp.text
    assert resp.json()["error"] == "stale_revision"
    detail = get_detail(client, case_a["app_id"])
    assert detail["notes"] == "first write"

    # A wrong-revision write cannot change ANOTHER record; B is untouched.
    resp = client.put(
        f"/applications/{case_a['app_id']}",
        json={"revision": case_b["revision"] + 100, "notes": "cross"},
        headers=JSON_HEADERS,
    )
    assert resp.status_code == 409, resp.text
    assert state_of(client, case_b["app_id"]) == ("preparing", case_b["revision"], 1)
    assert get_detail(client, case_b["app_id"])["notes"] is None


def test_writer_busy_answers_503(session_factory, engine) -> None:
    client, _clock = make_client(session_factory)
    case = fresh_preparing(client, session_factory, "fh-c3", listing_url=URL_A)

    lock = IngestionLock(engine)
    lock.acquire(reconcile=False)
    try:
        resp = client.put(
            f"/applications/{case['app_id']}",
            json={"revision": case["revision"], "notes": "x"},
            headers=JSON_HEADERS,
        )
        assert resp.status_code == 503, resp.text
        assert resp.json()["error"] == "writer_busy"
        assert state_of(client, case["app_id"]) == ("preparing", case["revision"], 1)
        # Reads keep working while the writer is busy.
        assert client.get(f"/applications/{case['app_id']}").status_code == 200
    finally:
        lock.release()


# --- 4. catalog identity through HTTP: alias, split, erasure, exclusions ------


def test_alias_create_captures_alias_own_anchor(session_factory) -> None:
    client, _clock = make_client(session_factory)
    # Merge trigger: ashby-teton UUID + a freehire mirror claiming the same
    # upstream board key (the proven M07A merge path).
    apply(
        session_factory,
        "ashby-teton",
        [obs(UUID1, "Role A", listing_url=f"https://jobs.ashbyhq.com/teton/{UUID1}")],
        when=NOW,
        tier=0,
    )
    apply(
        session_factory,
        "freehire",
        [
            obs(
                "fh-alias",
                "Role A (mirror)",
                upstream_source="ashby",
                upstream_external_id=f"teton:{UUID1}",
                listing_url=URL_A,
            )
        ],
        when=NOW,
    )
    with session_factory() as session:
        from sqlalchemy import select

        alias = session.execute(select(VacancyAlias)).scalar_one()
        alias_handle = alias.old_vacancy_id

    # Entry through the ALIAS handle resolves and issues a basis.
    entry = get_entry(client, alias_handle)
    assert entry["state"] == "resolved", entry
    created = create_via_http(client, alias_handle)
    app_id = created["id"]
    detail = get_detail(client, app_id)
    assert detail["identity"]["state"] == "resolved"
    assert detail["identity"]["target_handle"] == alias_handle
    assert detail["identity"]["anchor_occurrence_id"] is not None
    assert detail["role_context"] is not None


def test_split_preserves_the_record_on_its_captured_anchor(session_factory) -> None:
    client, _clock = make_client(session_factory)
    # One group of two occurrences linked by a canonical URL.
    apply(
        session_factory, "freehire", [obs("fh-s", "Split Role", listing_url=URL_SHARED)], when=NOW
    )
    apply(session_factory, "jobicy", [obs("jc-s", "Split Role", listing_url=URL_SHARED)], when=NOW)
    fh_occ = occurrence_id(session_factory, "freehire", "fh-s")
    jc_occ = occurrence_id(session_factory, "jobicy", "jc-s")
    with session_factory() as session:
        group = session.get(SourceOccurrence, fh_occ).vacancy_id
        assert session.get(SourceOccurrence, jc_occ).vacancy_id == group

    # One application on the merged group (no conflict: a single record).
    created = create_via_http(client, group)
    app_id = created["id"]
    assert get_detail(client, app_id)["identity"]["state"] == "resolved"

    # Split: reject the pair and replan in one transaction. The record follows
    # its captured anchor; it never auto-merges or guesses a join.
    with session_factory() as session:
        reject_pair(session, OccKey("freehire", "fh-s"), OccKey("jobicy", "jc-s"), MC, LATER)
        session.commit()
    with session_factory() as session:
        assert session.get(SourceOccurrence, fh_occ).vacancy_id == group
        assert session.get(SourceOccurrence, jc_occ).vacancy_id != group

    detail = get_detail(client, app_id)
    assert detail["id"] == app_id
    assert detail["identity"]["state"] == "resolved"
    assert detail["identity"]["current_vacancy_id"] == group
    assert detail["identity"]["basis"] is not None


def test_erasure_unlinks_over_http_without_payload_escape(session_factory) -> None:
    client, _clock = make_client(session_factory)
    occ_id, handle = seed_role(session_factory, "fh-e1", listing_url=URL_A)
    apply(
        session_factory, "jobicy", [obs("jc-e1", "Backend Engineer", listing_url=URL_A)], when=NOW
    )
    created = create_via_http(client, handle)
    app_id = created["id"]
    put_draft(
        client,
        app_id,
        created["revision"],
        {"cv_text": "Synthetic CV text.", "letter_text": "Synthetic letter."},
    )
    resp = client.put(
        f"/applications/{app_id}",
        json={"revision": 2, "notes": "Owner note survives."},
        headers=JSON_HEADERS,
    )
    assert resp.status_code == 200, resp.text

    # Required erasure removes the captured occurrence.
    with session_factory() as session:
        session.delete(session.get(SourceOccurrence, occ_id))
        session.commit()

    detail = get_detail(client, app_id)
    assert detail["identity"]["state"] == "unlinked"
    assert detail["identity"]["current_vacancy_id"] is None
    assert detail["identity"]["anchor_occurrence_id"] is None
    assert detail["identity"]["basis"] is None
    assert detail["role_context"] is None
    assert detail["notes"] == "Owner note survives."
    payload = json.dumps(detail)
    assert "Backend Engineer" not in payload
    assert "http" not in payload
    assert "freehire" not in payload

    # List projection: no title/employer for the unlinked record.
    listing = client.get("/applications").json()
    item = next(i for i in listing["items"] if i["id"] == app_id)
    assert item["current_title"] is None
    assert item["current_employer"] is None

    # Deletion stays possible after the association was lost.
    resp = client.post(
        f"/applications/{app_id}/delete",
        json={"revision": detail["revision"], "confirm": True},
        headers=JSON_HEADERS,
    )
    assert resp.status_code == 200, resp.text


def test_private_exclusions_respected_over_http(session_factory) -> None:
    _fh_occ, fh_handle = seed_role(
        session_factory, "fh-p1", listing_url=URL_A, title="Withheld Role"
    )
    _jc_occ, jc_handle = seed_role(
        session_factory, "jc-p1", source="jobicy", listing_url=URL_B, title="Visible Role"
    )
    exclusions = PrivateExclusions(namespaces=frozenset({"freehire"}), matching=MC)
    client, _clock = make_client(session_factory, exclusions=exclusions)

    # The excluded namespace cannot start an application.
    entry = get_entry(client, fh_handle)
    assert entry["state"] == "unavailable"
    assert entry["basis"] is None
    assert entry["role_context"] is None
    resp = client.post(
        "/applications",
        json={"target_handle": fh_handle, "basis": "forged"},
        headers=JSON_HEADERS,
    )
    assert resp.status_code in (409, 503), resp.text

    # An unaffected vacancy behaves completely normally.
    ok_entry = get_entry(client, jc_handle)
    assert ok_entry["state"] == "resolved"
    assert ok_entry["role_context"]["title"] == "Visible Role"
    created = create_via_http(client, jc_handle)
    assert created["identity"]["state"] == "resolved"

    # A merged vacancy with one excluded member is withheld WHOLE: create the
    # record where the source is permitted, then read it under the exclusion.
    local_client, _ = make_client(session_factory)
    _occ2, handle2 = seed_role(session_factory, "fh-p2", listing_url=URL_SHARED, title="Mixed Role")
    apply(session_factory, "jobicy", [obs("jc-p2", "Mixed Role", listing_url=URL_SHARED)], when=NOW)
    created2 = create_via_http(local_client, handle2)
    app2 = created2["id"]
    assert get_detail(local_client, app2)["identity"]["state"] == "resolved"

    detail = get_detail(client, app2)
    assert detail["identity"]["state"] == "unavailable"
    assert detail["identity"]["basis"] is None
    assert detail["role_context"] is None
    payload = json.dumps(detail)
    assert "Mixed Role" not in payload
    listing = client.get("/applications").json()
    item = next(i for i in listing["items"] if i["id"] == app2)
    assert item["current_title"] is None
    assert item["current_employer"] is None


# --- 5. strict header handling and streaming bounds over real HTTP -------------


def test_duplicate_and_malformed_headers_rejected_over_http(session_factory) -> None:
    client, _clock = make_client(session_factory)
    _occ_id, handle = seed_role(session_factory, "fh-h1", listing_url=URL_A)
    entry = get_entry(client, handle)
    good = json.dumps({"target_handle": handle, "basis": entry["basis"]}).encode()
    base = [("origin", LOOPBACK_ORIGIN), ("content-type", "application/json")]

    # Duplicate Content-Length (even identical values) is ambiguous: refused.
    resp = client.post(
        "/applications",
        content=good,
        headers=[*base, ("content-length", str(len(good))), ("content-length", str(len(good)))],
    )
    assert resp.status_code == 400, resp.text
    assert resp.json()["error"] == "invalid_request"

    # Duplicate Content-Type is refused.
    resp = client.post(
        "/applications",
        content=good,
        headers=[*base, ("content-type", "application/json")],
    )
    assert resp.status_code == 415, resp.text

    # Negative and non-digit Content-Length are malformed.
    for raw in ("-5", "+5", "abc", "5.0", ""):
        resp = client.post("/applications", content=good, headers=[*base, ("content-length", raw)])
        assert resp.status_code == 400, (raw, resp.text)
        assert resp.json()["error"] == "invalid_request"

    # Content-Length together with Transfer-Encoding is conflicting: refused.
    resp = client.post(
        "/applications",
        content=good,
        headers=[*base, ("content-length", str(len(good))), ("transfer-encoding", "chunked")],
    )
    assert resp.status_code == 400, resp.text

    # No writes from any rejected request.
    with session_factory() as session:
        count = session.execute(text("SELECT count(*) FROM applications")).scalar_one()
        assert count == 0


def test_streamed_body_bounded_without_content_length(session_factory) -> None:
    client, _clock = make_client(session_factory)
    _occ_id, handle = seed_role(session_factory, "fh-h2", listing_url=URL_A)
    entry = get_entry(client, handle)
    good = json.dumps({"target_handle": handle, "basis": entry["basis"]}).encode()
    base = [("origin", LOOPBACK_ORIGIN), ("content-type", "application/json")]

    # Chunked body (no Content-Length) over the cap is rejected WHILE
    # streaming — the whole body is never buffered first.
    def oversized():
        yield b'{"target_handle": 1, "basis": "'
        yield b"a" * (MAX_REQUEST_BYTES + 1)
        yield b'"}'

    resp = client.post("/applications", content=oversized(), headers=base)
    assert resp.status_code == 413, resp.text
    assert resp.json()["error"] == "body_too_large"
    assert "no-store" in resp.headers.get("cache-control", "")

    # A chunked body within the cap is served normally.
    def within():
        yield good[:10]
        yield good[10:]

    resp = client.post("/applications", content=within(), headers=base)
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "preparing"


def test_private_mode_boundary_and_log_redaction(session_factory, caplog) -> None:
    """Private mode: the boundary middleware + route guard enforce the exact
    configured origin, and logs record only method/category/status — never
    application text, tokens or links."""
    import logging

    from roleradar.deployment import PrivateDeployment

    deployment = PrivateDeployment(
        origin="https://example-machine.example-tailnet.ts.net",
        authority="example-machine.example-tailnet.ts.net",
        owner_login="owner@example.test",
    )
    clock = Clock(NOW)
    app = create_app(session_factory, make_sources(), now=clock, deployment=deployment)
    client = TestClient(app, base_url=deployment.origin, client=("127.0.0.1", 50000))
    identity_headers = {
        "Tailscale-User-Login": "owner@example.test",
        "Origin": deployment.origin,
        "Content-Type": "application/json",
    }
    secret_cv = "SECRET-CV-TEXT-555"
    secret_basis_probe = "SECRET-BASIS-666"

    with caplog.at_level(logging.INFO, logger="roleradar.private"):
        # A read with the exact identity passes the boundary.
        resp = client.get("/career-profile", headers={"Tailscale-User-Login": "owner@example.test"})
        assert resp.status_code == 200, resp.text

        # A mutation with the exact origin but a body carrying secrets: the
        # request is processed (schema error here) and nothing secret is logged.
        resp = client.put(
            "/career-profile",
            content=json.dumps(
                {"revision": 1, "display_name": secret_cv, "bogus_field": secret_basis_probe}
            ).encode(),
            headers=identity_headers,
        )
        assert resp.status_code == 422, resp.text
        assert secret_cv not in resp.text
        assert secret_basis_probe not in resp.text

        # Wrong origin on a private mutation is refused at the boundary.
        resp = client.put(
            "/career-profile",
            content=b"{}",
            headers={**identity_headers, "Origin": "https://evil.example.com"},
        )
        assert resp.status_code == 403, resp.text

        # Missing identity is refused.
        resp = client.get("/career-profile")
        assert resp.status_code == 403, resp.text

    logged = caplog.text
    assert secret_cv not in logged
    assert secret_basis_probe not in logged
    assert "career-profile" not in logged  # only the route CATEGORY is logged
    # No application rows were written by the refused/invalid requests.
    with session_factory() as session:
        count = session.execute(text("SELECT count(*) FROM applications")).scalar_one()
        assert count == 0
