"""M07B task-05 service + storage tests, part 1: profile, create/resume,
update, capture and selection validation (ADR 0010, migration 0009).

Runs against the disposable test database pointed to by
ROLERADAR_TEST_DATABASE_URL (provision an isolated PostgreSQL 17 cluster and
set both ROLERADAR_DATABASE_URL and ROLERADAR_TEST_DATABASE_URL to it). The
identity port is a typed fake (tests/test_m07b_store_helpers.py); the real
task-04 adapter is injected by task 13. Synthetic data only.
"""

from __future__ import annotations

from datetime import datetime

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from roleradar.applications import repository as repo
from roleradar.applications.contracts import (
    ApplicationError,
    CareerProfilePut,
    CreateApplicationRequest,
    DraftPut,
    EducationFactInput,
    ExperienceFactInput,
    SkillFactInput,
    UpdateApplicationRequest,
)
from roleradar.applications.service import ApplicationService
from roleradar.models import (
    Application,
    ApplicationDraft,
    ApplicationStatus,
    ApplicationStatusEvent,
    CareerProfile,
    VacancyDecision,
)
from tests.test_m07b_store_helpers import (
    LATER,
    NOW,
    FakeIdentity,
    FakeResolution,
    make_service,
    script_creation,
    seed_occurrence,
)


def _put_profile_body(revision: int, **kwargs: object) -> CareerProfilePut:
    return CareerProfilePut(revision=revision, **kwargs)  # type: ignore[arg-type]


def create_app(
    session_factory: sessionmaker,
    service: ApplicationService,
    identity: FakeIdentity,
    handle: int,
    occurrence_id: int,
    canon_id: int,
    when: datetime = NOW,
) -> int:
    with session_factory() as session:
        basis = script_creation(session, identity, handle, occurrence_id, canon_id)
    with session_factory() as session:
        detail = service.create_or_resume(
            session, CreateApplicationRequest(target_handle=handle, basis=basis), when
        )
        return int(detail.id)


def seed_profile_with_facts(
    session_factory: sessionmaker, service: ApplicationService
) -> dict[str, str]:
    """Put a profile with one experience + one education + one skill; return
    the server-assigned fact IDs keyed by kind."""
    with session_factory() as session:
        out = service.put_profile(
            session,
            _put_profile_body(
                1,
                display_name="Ada Example",
                contact_email="ada@example.test",
                summary="Synthetic summary",
                experience=[
                    ExperienceFactInput(
                        fact_id=None,
                        role="Backend Engineer",
                        organization="Example ApS",
                        start_date="2019-08-01",
                        end_date="2023-12-31",
                        skills=["Python"],
                        cv_line="Built Python services.",
                        evidence="Shipped and operated them.",
                    )
                ],
                education=[
                    EducationFactInput(
                        fact_id=None,
                        institution="Example University",
                        credential="MSc CS",
                        start_date="2015-09-01",
                        end_date="2019-06-30",
                    )
                ],
                skills=[SkillFactInput(fact_id=None, name="PostgreSQL")],
            ),
        )
    ids = {
        "experience": out.experience[0].fact_id,
        "education": out.education[0].fact_id,
        "skill": out.skills[0].fact_id,
    }
    assert all(ids.values())
    return ids


# --- profile -----------------------------------------------------------------


def test_empty_profile_usable_without_get_write(engine, session_factory) -> None:
    service, _identity, _clock = make_service(engine)
    with session_factory() as session:
        out = service.get_profile(session)
        assert out.revision == 1
        assert out.display_name is None
        assert out.education == [] and out.experience == [] and out.skills == []
        assert out.cleared_at is None
        # The GET wrote nothing: no singleton row exists yet.
        assert session.get(CareerProfile, 1) is None


def test_put_profile_creates_row_and_assigns_stable_ids(engine, session_factory) -> None:
    service, _identity, _clock = make_service(engine)
    ids = seed_profile_with_facts(session_factory, service)
    with session_factory() as session:
        out = service.get_profile(session)
        assert out.revision == 2  # virtual revision 1 + first write
        assert out.display_name == "Ada Example"
        assert out.experience[0].fact_id == ids["experience"]
        assert out.experience[0].start_date is not None
        assert out.experience[0].start_date.isoformat() == "2019-08-01"
        assert out.skills[0].fact_id == ids["skill"]
        # Stable IDs are globally unique across all fact kinds.
        assert len({ids["experience"], ids["education"], ids["skill"]}) == 3
        row = session.get(CareerProfile, 1)
        assert row is not None and row.revision == 2


def test_put_profile_stale_revision_changes_nothing(engine, session_factory) -> None:
    service, _identity, _clock = make_service(engine)
    seed_profile_with_facts(session_factory, service)
    with session_factory() as session:
        with pytest.raises(ApplicationError) as exc:
            service.put_profile(session, _put_profile_body(1, display_name="Mallory"))
        assert exc.value.code == "stale_revision"
    with session_factory() as session:
        out = service.get_profile(session)
        assert out.display_name == "Ada Example"
        assert out.revision == 2


def test_put_profile_stale_revision_detected_before_fact_id_validation(
    engine, session_factory
) -> None:
    """Codex review fix: when another tab deletes a fact (or clears the
    profile), a pending save carrying the formerly valid fact IDs must fail
    with stale_revision — not validation_error — so the client's conflict
    recovery path (which only handles stale_revision) can engage."""
    service, _identity, _clock = make_service(engine)
    ids = seed_profile_with_facts(session_factory, service)

    # Another tab clears the profile, bumping the revision.
    with session_factory() as session:
        service.put_profile(
            session,
            CareerProfilePut(revision=2, confirmed_clear=True),
        )

    # This tab's pending save still carries the deleted fact ID at the old
    # revision. The revision conflict must be detected FIRST.
    with session_factory() as session:
        with pytest.raises(ApplicationError) as exc:
            service.put_profile(
                session,
                _put_profile_body(
                    2,
                    display_name="Ada Example",
                    experience=[
                        ExperienceFactInput(
                            fact_id=ids["experience"],
                            role="Backend Engineer",
                            organization="Example ApS",
                            start_date="2019-08-01",
                            end_date="2023-12-31",
                            skills=["Python"],
                            cv_line="Built Python services.",
                            evidence="Shipped and operated them.",
                        )
                    ],
                ),
            )
        assert exc.value.code == "stale_revision"


def test_put_profile_idempotent_retry_is_noop(engine, session_factory) -> None:
    service, _identity, _clock = make_service(engine)
    ids = seed_profile_with_facts(session_factory, service)
    body = _put_profile_body(
        2,
        display_name="Ada Example",
        contact_email="ada@example.test",
        summary="Updated synthetic summary",
        experience=[
            ExperienceFactInput(
                fact_id=ids["experience"],
                role="Backend Engineer",
                organization="Example ApS",
                start_date="2019-08-01",
                end_date="2023-12-31",
                skills=["Python"],
                cv_line="Built Python services.",
                evidence="Shipped and operated them.",
            )
        ],
        education=[
            EducationFactInput(
                fact_id=ids["education"],
                institution="Example University",
                credential="MSc CS",
                start_date="2015-09-01",
                end_date="2019-06-30",
            )
        ],
        skills=[SkillFactInput(fact_id=ids["skill"], name="PostgreSQL")],
    )
    with session_factory() as session:
        first = service.put_profile(session, body)
        assert first.revision == 3
        assert first.summary == "Updated synthetic summary"
    with session_factory() as session:
        # Identical retry (lost response / double click): desired state holds.
        retry = service.put_profile(session, body)
        assert retry.revision == 3
    with session_factory() as session:
        row = session.get(CareerProfile, 1)
        assert row is not None and row.revision == 3


def test_put_profile_rejects_implicit_erasure_of_populated_profile(engine, session_factory) -> None:
    service, _identity, _clock = make_service(engine)
    seed_profile_with_facts(session_factory, service)
    with session_factory() as session:
        with pytest.raises(ApplicationError) as exc:
            service.put_profile(session, _put_profile_body(2))
        assert exc.value.code == "validation_error"
        assert "confirmed clear" in exc.value.message
    with session_factory() as session:
        assert service.get_profile(session).display_name == "Ada Example"


def test_put_profile_rejects_foreign_and_cross_kind_ids(engine, session_factory) -> None:
    service, _identity, _clock = make_service(engine)
    ids = seed_profile_with_facts(session_factory, service)
    with session_factory() as session:
        # Foreign ID (not present in the profile).
        with pytest.raises(ApplicationError) as exc:
            service.put_profile(
                session,
                _put_profile_body(2, skills=[SkillFactInput(fact_id="skl-foreign", name="Rust")]),
            )
        assert exc.value.code == "validation_error"
        # Cross-kind: a skill ID presented as an education entry.
        with pytest.raises(ApplicationError) as exc:
            service.put_profile(
                session,
                _put_profile_body(
                    2,
                    education=[
                        EducationFactInput(fact_id=ids["skill"], institution="Example University")
                    ],
                ),
            )
        assert exc.value.code == "validation_error"
        # Duplicate ID across collections.
        with pytest.raises(ApplicationError) as exc:
            service.put_profile(
                session,
                _put_profile_body(
                    2,
                    experience=[ExperienceFactInput(fact_id=ids["skill"], role="Engineer")],
                    skills=[SkillFactInput(fact_id=ids["skill"], name="PostgreSQL")],
                ),
            )
        assert exc.value.code == "validation_error"


def test_put_profile_rejects_blank_required_text(engine, session_factory) -> None:
    service, _identity, _clock = make_service(engine)
    with session_factory() as session:
        with pytest.raises(ApplicationError) as exc:
            service.put_profile(
                session,
                _put_profile_body(1, experience=[ExperienceFactInput(fact_id=None, role="   ")]),
            )
        assert exc.value.code == "validation_error"


def test_confirmed_clear_discloses_and_respects_independent_copies(engine, session_factory) -> None:
    service, identity, _clock = make_service(engine)
    ids = seed_profile_with_facts(session_factory, service)
    occ_id, handle = seed_occurrence(session_factory)
    app_id = create_app(session_factory, service, identity, handle, occ_id, canon_id=handle)
    # Capture evidence into the draft (an independent copy).
    with session_factory() as session:
        service.update_application(
            session,
            app_id,
            UpdateApplicationRequest(
                revision=1,
                draft=DraftPut(
                    revision=1,
                    capture_profile_revision=2,
                    capture_fact_ids=[ids["experience"]],
                    selected_order=[ids["experience"]],
                ),
            ),
            NOW,
        )
    with session_factory() as session:
        cleared = service.put_profile(session, _put_profile_body(2, confirmed_clear=True))
        assert cleared.display_name is None
        assert cleared.experience == []
        assert cleared.cleared_at is not None
        assert cleared.revision == 3
    with session_factory() as session:
        # Repeat clear is an idempotent no-op.
        again = service.put_profile(session, _put_profile_body(3, confirmed_clear=True))
        assert again.revision == 3
        # The draft snapshot is an independent copy and survives the clear.
        detail = service.get_application(session, app_id, NOW)
        assert detail.draft is not None
        assert detail.draft.snapshot is not None
        assert detail.draft.snapshot.display_name == "Ada Example"
        assert [f.fact_id for f in detail.draft.snapshot.facts] == [ids["experience"]]


# --- create / resume -----------------------------------------------------------


def test_create_application_atomically_with_empty_draft(engine, session_factory) -> None:
    service, identity, _clock = make_service(engine)
    occ_id, handle = seed_occurrence(session_factory)
    app_id = create_app(session_factory, service, identity, handle, occ_id, canon_id=handle)
    with session_factory() as session:
        detail = service.get_application(session, app_id, NOW)
        assert detail.status == ApplicationStatus.PREPARING
        assert detail.revision == 1
        assert detail.identity.state == "resolved"
        assert detail.draft is not None
        assert detail.draft.revision == 1
        assert detail.draft.snapshot is None
        assert detail.draft.progress is None
        assert detail.draft.frozen is False
        assert detail.draft.letter_stale is False
        assert len(detail.history) == 1
        assert detail.history[0].from_status is None
        assert detail.history[0].to_status == ApplicationStatus.PREPARING
        # Atomic: application + draft + initial event all exist.
        assert session.get(ApplicationDraft, app_id) is not None
        events = session.execute(
            select(func.count())
            .select_from(ApplicationStatusEvent)
            .where(ApplicationStatusEvent.application_id == app_id)
        ).scalar_one()
        assert events == 1


def test_duplicate_create_resumes_instead_of_duplicating(engine, session_factory) -> None:
    service, identity, _clock = make_service(engine)
    occ_id, handle = seed_occurrence(session_factory)
    app_id = create_app(session_factory, service, identity, handle, occ_id, canon_id=handle)
    with session_factory() as session:
        basis = script_creation(session, identity, handle, occ_id, handle)
    with session_factory() as session:
        resumed = service.create_or_resume(
            session, CreateApplicationRequest(target_handle=handle, basis=basis), LATER
        )
        assert resumed.id == app_id
        assert resumed.revision == 1  # resume does not mutate the record
    with session_factory() as session:
        count = session.execute(select(func.count()).select_from(Application)).scalar_one()
        assert count == 1


def test_create_rejects_stale_basis(engine, session_factory) -> None:
    service, identity, _clock = make_service(engine)
    occ_id, handle = seed_occurrence(session_factory)
    with session_factory() as session:
        basis = script_creation(session, identity, handle, occ_id, handle)
        identity.invalidate(basis)
    with session_factory() as session:
        with pytest.raises(ApplicationError) as exc:
            service.create_or_resume(
                session, CreateApplicationRequest(target_handle=handle, basis=basis), NOW
            )
        assert exc.value.code == "stale_basis"


def test_create_rejects_ambiguous_auto_resume(engine, session_factory) -> None:
    service, identity, _clock = make_service(engine)
    occ1, handle1 = seed_occurrence(session_factory, "synth-1")
    occ2, handle2 = seed_occurrence(session_factory, "synth-2")
    app_a = create_app(session_factory, service, identity, handle1, occ1, canon_id=900)
    app_b = create_app(session_factory, service, identity, handle2, occ2, canon_id=901)
    # Both records now resolve to the same current target (a catalog merge).
    identity.resolutions[app_a] = FakeResolution(state="resolved", canon_id=900)
    identity.resolutions[app_b] = FakeResolution(state="resolved", canon_id=900)
    occ3, handle3 = seed_occurrence(session_factory, "synth-3")
    with session_factory() as session:
        basis = script_creation(session, identity, handle3, occ3, 900)
    with session_factory() as session:
        with pytest.raises(ApplicationError) as exc:
            service.create_or_resume(
                session, CreateApplicationRequest(target_handle=handle3, basis=basis), NOW
            )
        assert exc.value.code == "conflict"
    with session_factory() as session:
        # Both previously separate applications remain independently visible.
        count = session.execute(select(func.count()).select_from(Application)).scalar_one()
        assert count == 2


def test_create_does_not_alter_saved_or_dismissed_decisions(engine, session_factory) -> None:
    service, identity, _clock = make_service(engine)
    occ_id, handle = seed_occurrence(session_factory)
    with session_factory() as session:
        session.add(
            VacancyDecision(state="saved", decided_at=NOW, vacancy_id=handle, occurrence_id=occ_id)
        )
        session.commit()
    create_app(session_factory, service, identity, handle, occ_id, canon_id=handle)
    with session_factory() as session:
        decision = session.execute(select(VacancyDecision)).scalars().one()
        assert decision.state == "saved"
        assert decision.occurrence_id == occ_id


# --- update: notes, reminder, revisions, atomicity -------------------------------


def test_update_notes_and_reminder_date_boundaries(engine, session_factory) -> None:
    service, identity, _clock = make_service(engine)
    occ_id, handle = seed_occurrence(session_factory)
    app_id = create_app(session_factory, service, identity, handle, occ_id, canon_id=handle)
    with session_factory() as session:
        detail = service.update_application(
            session,
            app_id,
            UpdateApplicationRequest(revision=1, notes="  ", reminder_date="2027-01-15"),
            NOW,
        )
        # Blank notes normalize to missing; the date-only reminder round-trips.
        assert detail.notes is None
        assert detail.reminder_date is not None
        assert detail.reminder_date.isoformat() == "2027-01-15"
        assert detail.revision == 2
    with session_factory() as session:
        # Omitted fields keep their value.
        detail = service.update_application(
            session, app_id, UpdateApplicationRequest(revision=2, notes="Call before Friday"), NOW
        )
        assert detail.notes == "Call before Friday"
        assert detail.reminder_date is not None  # omitted -> kept
        # Explicit null clears.
        detail = service.update_application(
            session, app_id, UpdateApplicationRequest(revision=3, reminder_date=None), NOW
        )
        assert detail.reminder_date is None
        assert detail.notes == "Call before Friday"  # omitted -> kept
    # Structural date validation: ints and malformed strings never decode.
    with pytest.raises(ValueError):
        UpdateApplicationRequest(revision=1, reminder_date=0)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        UpdateApplicationRequest(revision=1, reminder_date="2027-1-15")  # type: ignore[arg-type]


def test_update_stale_revision_changes_nothing(engine, session_factory) -> None:
    service, identity, _clock = make_service(engine)
    occ_id, handle = seed_occurrence(session_factory)
    app_id = create_app(session_factory, service, identity, handle, occ_id, canon_id=handle)
    with session_factory() as session:
        service.update_application(
            session, app_id, UpdateApplicationRequest(revision=1, notes="first"), NOW
        )
    with session_factory() as session:
        with pytest.raises(ApplicationError) as exc:
            service.update_application(
                session, app_id, UpdateApplicationRequest(revision=1, notes="stale write"), NOW
            )
        assert exc.value.code == "stale_revision"
    with session_factory() as session:
        app = session.get(Application, app_id)
        assert app is not None
        assert app.notes == "first"
        assert app.revision == 2


def test_update_identical_retry_is_noop(engine, session_factory) -> None:
    service, identity, _clock = make_service(engine)
    occ_id, handle = seed_occurrence(session_factory)
    app_id = create_app(session_factory, service, identity, handle, occ_id, canon_id=handle)
    body = UpdateApplicationRequest(revision=1, notes="same note")
    with session_factory() as session:
        first = service.update_application(session, app_id, body, NOW)
        assert first.revision == 2
    with session_factory() as session:
        retry = service.update_application(session, app_id, body, NOW)
        assert retry.revision == 2  # desired state already holds
        assert retry.notes == "same note"


def test_update_is_one_transaction_rollback_on_failure(engine, session_factory) -> None:
    service, identity, _clock = make_service(engine)
    occ_id, handle = seed_occurrence(session_factory)
    app_id = create_app(session_factory, service, identity, handle, occ_id, canon_id=handle)
    with session_factory() as session:
        # Valid notes change combined with an invalid draft capture: the whole
        # mutation rolls back — no partial writes.
        with pytest.raises(ApplicationError) as exc:
            service.update_application(
                session,
                app_id,
                UpdateApplicationRequest(
                    revision=1,
                    notes="must not persist",
                    draft=DraftPut(
                        revision=1, capture_profile_revision=1, capture_fact_ids=["exp-foreign"]
                    ),
                ),
                NOW,
            )
        assert exc.value.code in ("validation_error", "stale_revision")
    with session_factory() as session:
        app = session.get(Application, app_id)
        assert app is not None
        assert app.notes is None
        assert app.revision == 1


def test_update_rolls_back_on_database_error(engine, session_factory, monkeypatch) -> None:
    service, identity, _clock = make_service(engine)
    occ_id, handle = seed_occurrence(session_factory)
    app_id = create_app(session_factory, service, identity, handle, occ_id, canon_id=handle)

    def boom(*args: object, **kwargs: object) -> None:
        raise SQLAlchemyError("synthetic database failure")

    monkeypatch.setattr(repo, "ensure_draft", boom)
    with session_factory() as session:
        with pytest.raises(ApplicationError) as exc:
            service.update_application(
                session,
                app_id,
                UpdateApplicationRequest(
                    revision=1, notes="x", draft=DraftPut(revision=1, cv_text="y")
                ),
                NOW,
            )
        assert exc.value.code == "unavailable"
    with session_factory() as session:
        app = session.get(Application, app_id)
        assert app is not None
        assert app.notes is None
        assert app.revision == 1


def test_update_rejects_explicit_null_draft(engine, session_factory) -> None:
    service, identity, _clock = make_service(engine)
    occ_id, handle = seed_occurrence(session_factory)
    app_id = create_app(session_factory, service, identity, handle, occ_id, canon_id=handle)
    with session_factory() as session:
        body = UpdateApplicationRequest(revision=1)
        body.model_fields_set.add("draft")  # explicit JSON null
        with pytest.raises(ApplicationError) as exc:
            service.update_application(session, app_id, body, NOW)
        assert exc.value.code == "validation_error"


# --- draft capture and selection validation ---------------------------------------


def test_capture_builds_independent_snapshot(engine, session_factory) -> None:
    service, identity, _clock = make_service(engine)
    ids = seed_profile_with_facts(session_factory, service)
    occ_id, handle = seed_occurrence(session_factory)
    app_id = create_app(session_factory, service, identity, handle, occ_id, canon_id=handle)
    with session_factory() as session:
        detail = service.update_application(
            session,
            app_id,
            UpdateApplicationRequest(
                revision=1,
                draft=DraftPut(
                    revision=1,
                    capture_profile_revision=2,
                    capture_fact_ids=[ids["experience"], ids["skill"]],
                    selected_order=[ids["skill"], ids["experience"]],
                    overrides={ids["experience"]: {"included": True, "cv_line": "Override line."}},
                ),
            ),
            NOW,
        )
        draft = detail.draft
        assert draft is not None and draft.snapshot is not None
        assert draft.snapshot.profile_revision == 2
        assert draft.snapshot.display_name == "Ada Example"
        assert [f.fact_id for f in draft.snapshot.facts] == [ids["experience"], ids["skill"]]
        assert draft.snapshot.facts[0].kind == "experience"
        assert draft.snapshot.facts[1].kind == "skill"
        assert draft.snapshot.facts[1].skill == "PostgreSQL"
        assert draft.selected_order == [ids["skill"], ids["experience"]]
        assert draft.overrides[ids["experience"]].cv_line == "Override line."
        # Only owner-authored profile content enters the snapshot.
        assert draft.snapshot.facts[0].role == "Backend Engineer"


def test_capture_validates_profile_revision_and_ids(engine, session_factory) -> None:
    service, identity, _clock = make_service(engine)
    ids = seed_profile_with_facts(session_factory, service)
    occ_id, handle = seed_occurrence(session_factory)
    app_id = create_app(session_factory, service, identity, handle, occ_id, canon_id=handle)
    with session_factory() as session:
        # Stale profile revision.
        with pytest.raises(ApplicationError) as exc:
            service.update_application(
                session,
                app_id,
                UpdateApplicationRequest(
                    revision=1,
                    draft=DraftPut(revision=1, capture_profile_revision=1, capture_fact_ids=[]),
                ),
                NOW,
            )
        assert exc.value.code == "stale_revision"
        # Foreign capture ID.
        with pytest.raises(ApplicationError) as exc:
            service.update_application(
                session,
                app_id,
                UpdateApplicationRequest(
                    revision=1,
                    draft=DraftPut(
                        revision=1, capture_profile_revision=2, capture_fact_ids=["exp-foreign"]
                    ),
                ),
                NOW,
            )
        assert exc.value.code == "validation_error"
        # Duplicate capture IDs (bounds checked before any lookup).
        with pytest.raises(ApplicationError) as exc:
            service.update_application(
                session,
                app_id,
                UpdateApplicationRequest(
                    revision=1,
                    draft=DraftPut(
                        revision=1,
                        capture_profile_revision=2,
                        capture_fact_ids=[ids["experience"], ids["experience"]],
                    ),
                ),
                NOW,
            )
        assert exc.value.code == "validation_error"
        # Blank and over-long IDs.
        for bad in ("", "   ", "x" * 65):
            with pytest.raises(ApplicationError) as exc:
                service.update_application(
                    session,
                    app_id,
                    UpdateApplicationRequest(
                        revision=1,
                        draft=DraftPut(
                            revision=1, capture_profile_revision=2, capture_fact_ids=[bad]
                        ),
                    ),
                    NOW,
                )
            assert exc.value.code == "validation_error"


def test_selection_requires_snapshot_and_membership(engine, session_factory) -> None:
    service, identity, _clock = make_service(engine)
    ids = seed_profile_with_facts(session_factory, service)
    occ_id, handle = seed_occurrence(session_factory)
    app_id = create_app(session_factory, service, identity, handle, occ_id, canon_id=handle)
    with session_factory() as session:
        # Selected order without any captured evidence.
        with pytest.raises(ApplicationError) as exc:
            service.update_application(
                session,
                app_id,
                UpdateApplicationRequest(
                    revision=1, draft=DraftPut(revision=1, selected_order=[ids["experience"]])
                ),
                NOW,
            )
        assert exc.value.code == "validation_error"
        # Capture one fact, then select a fact outside the snapshot.
        service.update_application(
            session,
            app_id,
            UpdateApplicationRequest(
                revision=1,
                draft=DraftPut(
                    revision=1,
                    capture_profile_revision=2,
                    capture_fact_ids=[ids["experience"]],
                    selected_order=[ids["experience"]],
                ),
            ),
            NOW,
        )
    with session_factory() as session:
        with pytest.raises(ApplicationError) as exc:
            service.update_application(
                session,
                app_id,
                UpdateApplicationRequest(
                    revision=2, draft=DraftPut(revision=2, selected_order=[ids["skill"]])
                ),
                NOW,
            )
        assert exc.value.code == "validation_error"
        with pytest.raises(ApplicationError) as exc:
            service.update_application(
                session,
                app_id,
                UpdateApplicationRequest(
                    revision=2,
                    draft=DraftPut(revision=2, overrides={ids["skill"]: {"included": True}}),
                ),
                NOW,
            )
        assert exc.value.code == "validation_error"


def test_override_empty_string_preserved_as_deliberate_suppression(
    engine, session_factory
) -> None:
    """Codex review fix: an empty-string cv_line is a deliberate suppression
    (keep the fact heading, drop the wording), NOT a request to fall back to
    the captured wording. null is the explicit 'Use captured wording' action.
    Normalizing "" to null would silently resurrect the removed text."""
    service, identity, _clock = make_service(engine)
    ids = seed_profile_with_facts(session_factory, service)
    occ_id, handle = seed_occurrence(session_factory)
    app_id = create_app(session_factory, service, identity, handle, occ_id, canon_id=handle)
    with session_factory() as session:
        # Capture evidence first so overrides resolve against the snapshot.
        service.update_application(
            session,
            app_id,
            UpdateApplicationRequest(
                revision=1,
                draft=DraftPut(
                    revision=1,
                    capture_profile_revision=2,
                    capture_fact_ids=[ids["experience"]],
                    selected_order=[ids["experience"]],
                ),
            ),
            NOW,
        )
    with session_factory() as session:
        # Set a non-empty override, then deliberately clear it to "".
        detail = service.update_application(
            session,
            app_id,
            UpdateApplicationRequest(
                revision=2,
                draft=DraftPut(
                    revision=2,
                    overrides={
                        ids["experience"]: {"included": True, "cv_line": "Custom wording."}
                    },
                ),
            ),
            NOW,
        )
        assert detail.draft is not None
        assert detail.draft.overrides[ids["experience"]].cv_line == "Custom wording."

    with session_factory() as session:
        # Deliberate suppression: empty string must survive the round-trip.
        detail = service.update_application(
            session,
            app_id,
            UpdateApplicationRequest(
                revision=3,
                draft=DraftPut(
                    revision=3,
                    overrides={ids["experience"]: {"included": True, "cv_line": ""}},
                ),
            ),
            NOW,
        )
        assert detail.draft is not None
        assert detail.draft.overrides[ids["experience"]].cv_line == ""

    # Re-read from the database: the empty string must persist, not become null.
    with session_factory() as session:
        detail = service.get_application(session, app_id, NOW)
        assert detail.draft is not None
        assert detail.draft.overrides[ids["experience"]].cv_line == ""

    with session_factory() as session:
        # Explicit null reverts to the captured wording (the deliberate
        # 'Use captured wording' action) — a different meaning from "".
        detail = service.update_application(
            session,
            app_id,
            UpdateApplicationRequest(
                revision=4,
                draft=DraftPut(
                    revision=4,
                    overrides={ids["experience"]: {"included": True, "cv_line": None}},
                ),
            ),
            NOW,
        )
        assert detail.draft is not None
        assert detail.draft.overrides[ids["experience"]].cv_line is None
