"""M07B task-05 service + storage tests, part 2: letter staleness, submission
and status transitions, list projection, history bounding, delete, writer
lock and privacy (ADR 0010, migration 0009).

Runs against the disposable test database pointed to by
ROLERADAR_TEST_DATABASE_URL. Synthetic data only; the identity port is the
typed fake from tests/test_m07b_store_helpers.py.
"""

from __future__ import annotations

import logging
from datetime import timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from roleradar.applications.contracts import (
    MAX_HISTORY,
    ApplicationError,
    ApplicationListQuery,
    ApplicationStatus,
    CareerProfilePut,
    DeleteApplicationRequest,
    DraftPut,
    RoleContextOut,
    StatusTransitionRequest,
    UpdateApplicationRequest,
)
from roleradar.applications.service import ApplicationService
from roleradar.ingestion.lock import IngestionLock
from roleradar.models import (
    Application,
    ApplicationDraft,
    ApplicationStatusEvent,
    SourceOccurrence,
)
from tests.test_m07b_store_helpers import (
    LATER,
    MUCH_LATER,
    NOW,
    FakeIdentity,
    FakeResolution,
    make_service,
    seed_occurrence,
)
from tests.test_m07b_store_service import create_app, seed_profile_with_facts


def _capture_and_save_letter(
    session_factory: sessionmaker,
    service: ApplicationService,
    app_id: int,
    ids: dict[str, str],
) -> None:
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
        service.update_application(
            session,
            app_id,
            UpdateApplicationRequest(
                revision=2, draft=DraftPut(revision=2, letter_text="Dear Example ApS, ...")
            ),
            NOW,
        )


def _submit(
    session_factory: sessionmaker,
    service: ApplicationService,
    app_id: int,
    revision: int,
    **kwargs: object,
) -> None:
    with session_factory() as session:
        detail = service.get_application(session, app_id, NOW)
        basis = detail.identity.basis
        assert basis is not None
    with session_factory() as session:
        service.transition_status(
            session,
            app_id,
            StatusTransitionRequest(
                revision=revision,
                to_status=ApplicationStatus.APPLIED,
                confirm_submit=True,
                basis=basis,
                **kwargs,  # type: ignore[arg-type]
            ),
            NOW,
        )


# --- letter staleness ------------------------------------------------------------


def test_letter_staleness_lifecycle_keep_regenerate_edit(engine, session_factory) -> None:
    service, identity, _clock = make_service(engine)
    ids = seed_profile_with_facts(session_factory, service)
    occ_id, handle = seed_occurrence(session_factory)
    app_id = create_app(session_factory, service, identity, handle, occ_id, canon_id=handle)
    _capture_and_save_letter(session_factory, service, app_id, ids)
    with session_factory() as session:
        detail = service.get_application(session, app_id, NOW)
        assert detail.draft is not None and detail.draft.letter_stale is False

    # A real selection change (evidence refresh + ordering) stales the letter.
    with session_factory() as session:
        detail = service.update_application(
            session,
            app_id,
            UpdateApplicationRequest(
                revision=3,
                draft=DraftPut(
                    revision=3,
                    capture_profile_revision=2,
                    capture_fact_ids=[ids["experience"], ids["skill"]],
                    selected_order=[ids["skill"], ids["experience"]],
                ),
            ),
            NOW,
        )
        assert detail.draft is not None and detail.draft.letter_stale is True

    # Deliberate keep: resend the IDENTICAL letter text — resolves the warning.
    with session_factory() as session:
        detail = service.update_application(
            session,
            app_id,
            UpdateApplicationRequest(
                revision=4, draft=DraftPut(revision=4, letter_text="Dear Example ApS, ...")
            ),
            NOW,
        )
        assert detail.draft is not None and detail.draft.letter_stale is False

    # Another selection change stales it again; an edit resolves it.
    with session_factory() as session:
        detail = service.update_application(
            session,
            app_id,
            UpdateApplicationRequest(
                revision=5, draft=DraftPut(revision=5, selected_order=[ids["experience"]])
            ),
            NOW,
        )
        assert detail.draft is not None and detail.draft.letter_stale is True
    with session_factory() as session:
        detail = service.update_application(
            session,
            app_id,
            UpdateApplicationRequest(
                revision=6,
                draft=DraftPut(revision=6, letter_text="Dear Example ApS, edited ..."),
            ),
            NOW,
        )
        assert detail.draft is not None and detail.draft.letter_stale is False
        assert detail.draft.letter_text == "Dear Example ApS, edited ..."


def test_notes_and_progress_do_not_stale_letter(engine, session_factory) -> None:
    service, identity, _clock = make_service(engine)
    ids = seed_profile_with_facts(session_factory, service)
    occ_id, handle = seed_occurrence(session_factory)
    app_id = create_app(session_factory, service, identity, handle, occ_id, canon_id=handle)
    _capture_and_save_letter(session_factory, service, app_id, ids)
    with session_factory() as session:
        detail = service.update_application(
            session,
            app_id,
            UpdateApplicationRequest(
                revision=3, notes="unrelated note", draft=DraftPut(revision=3, progress="cv")
            ),
            NOW,
        )
        assert detail.draft is not None and detail.draft.letter_stale is False
        assert detail.draft.progress is not None and detail.draft.progress.value == "cv"


def test_identical_recapture_is_not_a_selection_change(engine, session_factory) -> None:
    service, identity, _clock = make_service(engine)
    ids = seed_profile_with_facts(session_factory, service)
    occ_id, handle = seed_occurrence(session_factory)
    app_id = create_app(session_factory, service, identity, handle, occ_id, canon_id=handle)
    _capture_and_save_letter(session_factory, service, app_id, ids)
    with session_factory() as session:
        # Re-capture the same facts at the same profile revision: no real change.
        detail = service.update_application(
            session,
            app_id,
            UpdateApplicationRequest(
                revision=3,
                draft=DraftPut(
                    revision=3,
                    capture_profile_revision=2,
                    capture_fact_ids=[ids["experience"]],
                    selected_order=[ids["experience"]],
                ),
            ),
            NOW,
        )
        assert detail.draft is not None and detail.draft.letter_stale is False
        assert detail.revision == 3  # no-op: desired state already held


def test_staleness_persists_across_service_restart(engine, session_factory) -> None:
    service, identity, _clock = make_service(engine)
    ids = seed_profile_with_facts(session_factory, service)
    occ_id, handle = seed_occurrence(session_factory)
    app_id = create_app(session_factory, service, identity, handle, occ_id, canon_id=handle)
    _capture_and_save_letter(session_factory, service, app_id, ids)
    with session_factory() as session:
        service.update_application(
            session,
            app_id,
            UpdateApplicationRequest(
                revision=3,
                draft=DraftPut(
                    revision=3,
                    capture_profile_revision=2,
                    capture_fact_ids=[ids["experience"], ids["skill"]],
                    selected_order=[ids["experience"], ids["skill"]],
                ),
            ),
            NOW,
        )
    # A brand-new service instance (restart) over the same database: the
    # durable revision pair — not updated_at — drives the served flag.
    restarted, restarted_identity, _ = make_service(engine)
    restarted_identity.creation.update(identity.creation)
    restarted_identity.resolutions.update(identity.resolutions)
    with session_factory() as session:
        detail = restarted.get_application(session, app_id, MUCH_LATER)
        assert detail.draft is not None and detail.draft.letter_stale is True
        draft_row = session.get(ApplicationDraft, app_id)
        assert draft_row is not None
        assert draft_row.letter_selection_revision is not None
        assert draft_row.selection_revision > draft_row.letter_selection_revision


def test_submission_blocked_by_unresolved_stale_letter(engine, session_factory) -> None:
    service, identity, _clock = make_service(engine)
    ids = seed_profile_with_facts(session_factory, service)
    occ_id, handle = seed_occurrence(session_factory)
    app_id = create_app(session_factory, service, identity, handle, occ_id, canon_id=handle)
    _capture_and_save_letter(session_factory, service, app_id, ids)
    with session_factory() as session:
        service.update_application(
            session,
            app_id,
            UpdateApplicationRequest(
                revision=3,
                draft=DraftPut(
                    revision=3,
                    capture_profile_revision=2,
                    capture_fact_ids=[ids["experience"], ids["skill"]],
                    selected_order=[ids["experience"], ids["skill"]],
                ),
            ),
            NOW,
        )
    with session_factory() as session:
        detail = service.get_application(session, app_id, NOW)
        basis = detail.identity.basis
        assert basis is not None
        assert detail.draft is not None and detail.draft.letter_stale is True
    with session_factory() as session:
        with pytest.raises(ApplicationError) as exc:
            service.transition_status(
                session,
                app_id,
                StatusTransitionRequest(
                    revision=4,
                    to_status=ApplicationStatus.APPLIED,
                    confirm_submit=True,
                    basis=basis,
                    acknowledge_missing_cv=True,  # CV absent; letter present but stale
                ),
                NOW,
            )
        assert exc.value.code == "invalid_transition"
        assert "stale" in exc.value.message
    # Deliberate keep resolves it; submission then succeeds.
    with session_factory() as session:
        service.update_application(
            session,
            app_id,
            UpdateApplicationRequest(
                revision=4, draft=DraftPut(revision=4, letter_text="Dear Example ApS, ...")
            ),
            NOW,
        )
    _submit(session_factory, service, app_id, revision=5, acknowledge_missing_cv=True)
    with session_factory() as session:
        detail = service.get_application(session, app_id, NOW)
        assert detail.status == ApplicationStatus.APPLIED


# --- submission and status transitions --------------------------------------------


def test_first_submission_requires_confirmation_basis_and_acknowledgments(
    engine, session_factory
) -> None:
    service, identity, _clock = make_service(engine)
    occ_id, handle = seed_occurrence(session_factory)
    app_id = create_app(session_factory, service, identity, handle, occ_id, canon_id=handle)

    with session_factory() as session:
        # No explicit confirmation.
        with pytest.raises(ApplicationError) as exc:
            service.transition_status(
                session,
                app_id,
                StatusTransitionRequest(revision=1, to_status=ApplicationStatus.APPLIED),
                NOW,
            )
        assert exc.value.code == "invalid_transition"
        # Confirmation but no fresh basis.
        with pytest.raises(ApplicationError) as exc:
            service.transition_status(
                session,
                app_id,
                StatusTransitionRequest(
                    revision=1, to_status=ApplicationStatus.APPLIED, confirm_submit=True
                ),
                NOW,
            )
        assert exc.value.code == "stale_basis"
        # Direct preparing -> interview is not the first submission path.
        with pytest.raises(ApplicationError) as exc:
            service.transition_status(
                session,
                app_id,
                StatusTransitionRequest(
                    revision=1, to_status=ApplicationStatus.INTERVIEW, confirm_submit=True
                ),
                NOW,
            )
        assert exc.value.code == "invalid_transition"

    with session_factory() as session:
        detail = service.get_application(session, app_id, NOW)
        basis = detail.identity.basis
        assert basis is not None
    with session_factory() as session:
        # Missing documents require explicit acknowledgment.
        with pytest.raises(ApplicationError) as exc:
            service.transition_status(
                session,
                app_id,
                StatusTransitionRequest(
                    revision=1,
                    to_status=ApplicationStatus.APPLIED,
                    confirm_submit=True,
                    basis=basis,
                ),
                NOW,
            )
        assert exc.value.code == "invalid_transition"
        assert "CV" in exc.value.message
        # Acknowledging both missing documents allows the submission.
        detail = service.transition_status(
            session,
            app_id,
            StatusTransitionRequest(
                revision=1,
                to_status=ApplicationStatus.APPLIED,
                confirm_submit=True,
                basis=basis,
                acknowledge_missing_cv=True,
                acknowledge_missing_letter=True,
            ),
            NOW,
        )
        assert detail.status == ApplicationStatus.APPLIED
        assert detail.revision == 2
        assert detail.draft is not None and detail.draft.frozen is True
        assert len(detail.history) == 2
        assert detail.history[-1].from_status == ApplicationStatus.PREPARING
        assert detail.history[-1].to_status == ApplicationStatus.APPLIED


def test_submission_requires_resolved_target(engine, session_factory) -> None:
    service, identity, _clock = make_service(engine)
    occ_id, handle = seed_occurrence(session_factory)
    app_id = create_app(session_factory, service, identity, handle, occ_id, canon_id=handle)
    with session_factory() as session:
        # A valid application-bound target basis issued while resolved...
        detail = service.get_application(session, app_id, NOW)
        assert detail.identity.state == "resolved"
        basis = detail.identity.basis
        assert basis is not None
    # ...then the target association is lost (source loss / erasure).
    identity.resolutions[app_id] = FakeResolution(state="unlinked", title=None, employer=None)
    with session_factory() as session:
        detail = service.get_application(session, app_id, NOW)
        assert detail.identity.state == "unlinked"
        assert detail.identity.basis is None
        assert detail.role_context is None  # fail closed
    with session_factory() as session:
        with pytest.raises(ApplicationError) as exc:
            service.transition_status(
                session,
                app_id,
                StatusTransitionRequest(
                    revision=1,
                    to_status=ApplicationStatus.APPLIED,
                    confirm_submit=True,
                    basis=basis,
                    acknowledge_missing_cv=True,
                    acknowledge_missing_letter=True,
                ),
                NOW,
            )
        assert exc.value.code == "stale_target"


def test_repeated_status_confirmation_appends_no_duplicate_event(engine, session_factory) -> None:
    service, identity, _clock = make_service(engine)
    occ_id, handle = seed_occurrence(session_factory)
    app_id = create_app(session_factory, service, identity, handle, occ_id, canon_id=handle)
    _submit(
        session_factory,
        service,
        app_id,
        revision=1,
        acknowledge_missing_cv=True,
        acknowledge_missing_letter=True,
    )
    with session_factory() as session:
        # Double click / lost response: repeat of the current status is a no-op.
        detail = service.transition_status(
            session,
            app_id,
            StatusTransitionRequest(revision=2, to_status=ApplicationStatus.APPLIED),
            LATER,
        )
        assert detail.status == ApplicationStatus.APPLIED
        assert len(detail.history) == 2
        assert detail.revision == 2


def test_corrections_among_submitted_statuses_use_revision_alone(engine, session_factory) -> None:
    service, identity, _clock = make_service(engine)
    occ_id, handle = seed_occurrence(session_factory)
    app_id = create_app(session_factory, service, identity, handle, occ_id, canon_id=handle)
    _submit(
        session_factory,
        service,
        app_id,
        revision=1,
        acknowledge_missing_cv=True,
        acknowledge_missing_letter=True,
    )
    with session_factory() as session:
        # Correction with a null basis, revision alone.
        detail = service.transition_status(
            session,
            app_id,
            StatusTransitionRequest(revision=2, to_status=ApplicationStatus.INTERVIEW),
            LATER,
        )
        assert detail.status == ApplicationStatus.INTERVIEW
        assert len(detail.history) == 3
    with session_factory() as session:
        # Regression to preparing is refused.
        with pytest.raises(ApplicationError) as exc:
            service.transition_status(
                session,
                app_id,
                StatusTransitionRequest(revision=3, to_status=ApplicationStatus.PREPARING),
                NOW,
            )
        assert exc.value.code == "invalid_transition"
        # Stale revision on a real change.
        with pytest.raises(ApplicationError) as exc:
            service.transition_status(
                session,
                app_id,
                StatusTransitionRequest(revision=2, to_status=ApplicationStatus.OFFER),
                NOW,
            )
        assert exc.value.code == "stale_revision"


def test_submitted_corrections_survive_source_loss(engine, session_factory) -> None:
    service, identity, _clock = make_service(engine)
    occ_id, handle = seed_occurrence(session_factory)
    app_id = create_app(session_factory, service, identity, handle, occ_id, canon_id=handle)
    _submit(
        session_factory,
        service,
        app_id,
        revision=1,
        acknowledge_missing_cv=True,
        acknowledge_missing_letter=True,
    )
    # Erase the captured anchor (retention purge / required erasure): the FK
    # clears SET NULL without cascading loss of the personal record.
    with session_factory() as session:
        occurrence = session.get(SourceOccurrence, occ_id)
        assert occurrence is not None
        session.delete(occurrence)
        session.commit()
    identity.resolutions[app_id] = FakeResolution(state="unlinked", title=None, employer=None)
    with session_factory() as session:
        app = session.get(Application, app_id)
        assert app is not None and app.anchor_occurrence_id is None
        # Correction among submitted statuses stays possible after source loss.
        detail = service.transition_status(
            session,
            app_id,
            StatusTransitionRequest(revision=2, to_status=ApplicationStatus.REJECTED),
            MUCH_LATER,
        )
        assert detail.status == ApplicationStatus.REJECTED
        assert detail.identity.state == "unlinked"
        assert detail.role_context is None
        assert detail.draft is not None and detail.draft.frozen is True
        # Notes remain editable in every status.
        detail = service.update_application(
            session, app_id, UpdateApplicationRequest(revision=3, notes="kept private"), NOW
        )
        assert detail.notes == "kept private"


def test_frozen_snapshot_rejects_draft_edits_but_not_notes(engine, session_factory) -> None:
    service, identity, _clock = make_service(engine)
    occ_id, handle = seed_occurrence(session_factory)
    app_id = create_app(session_factory, service, identity, handle, occ_id, canon_id=handle)
    with session_factory() as session:
        service.update_application(
            session,
            app_id,
            UpdateApplicationRequest(
                revision=1, draft=DraftPut(revision=1, cv_text="Final CV text")
            ),
            NOW,
        )
    _submit(session_factory, service, app_id, revision=2, acknowledge_missing_letter=True)
    with session_factory() as session:
        with pytest.raises(ApplicationError) as exc:
            service.update_application(
                session,
                app_id,
                UpdateApplicationRequest(
                    revision=3, draft=DraftPut(revision=3, cv_text="changed after submit")
                ),
                NOW,
            )
        assert exc.value.code == "validation_error"
        # The frozen text is untouched.
        detail = service.get_application(session, app_id, NOW)
        assert detail.draft is not None
        assert detail.draft.cv_text == "Final CV text"
        assert detail.draft.frozen is True


# --- list ------------------------------------------------------------------------


def _create_three_apps(
    session_factory: sessionmaker, service: ApplicationService, identity: FakeIdentity
) -> list[int]:
    ids = []
    for index, when in enumerate((NOW, LATER, MUCH_LATER)):
        occ_id, handle = seed_occurrence(session_factory, f"synth-{index}")
        ids.append(
            create_app(
                session_factory, service, identity, handle, occ_id, canon_id=handle, when=when
            )
        )
    return ids


def test_list_pagination_deterministic_order_and_counts(engine, session_factory) -> None:
    service, identity, _clock = make_service(engine)
    app_ids = _create_three_apps(session_factory, service, identity)
    with session_factory() as session:
        out = service.list_applications(session, ApplicationListQuery(), MUCH_LATER)
        assert out.total == 3
        assert [item.id for item in out.items] == list(reversed(app_ids))  # newest first
        assert out.counts == {"preparing": 3}
        assert out.limit == 20 and out.offset == 0
        # Bounded page.
        page = service.list_applications(session, ApplicationListQuery(limit=2), MUCH_LATER)
        assert [item.id for item in page.items] == list(reversed(app_ids))[:2]
        page2 = service.list_applications(
            session, ApplicationListQuery(limit=2, offset=2), MUCH_LATER
        )
        assert [item.id for item in page2.items] == list(reversed(app_ids))[2:]
        # Stable ID tie-break on identical updated_at.
        occ_id, handle = seed_occurrence(session_factory, "synth-tie")
        tie_id = create_app(
            session_factory, service, identity, handle, occ_id, canon_id=handle, when=MUCH_LATER
        )
        tied = service.list_applications(session, ApplicationListQuery(limit=2), MUCH_LATER)
        assert tied.items[0].id == tie_id  # same updated_at, higher ID first


def test_list_status_filter_and_filtered_counts(engine, session_factory) -> None:
    service, identity, _clock = make_service(engine)
    app_ids = _create_three_apps(session_factory, service, identity)
    _submit(
        session_factory,
        service,
        app_ids[0],
        revision=1,
        acknowledge_missing_cv=True,
        acknowledge_missing_letter=True,
    )
    with session_factory() as session:
        out = service.list_applications(session, ApplicationListQuery(), MUCH_LATER)
        assert out.total == 3
        assert out.counts == {"preparing": 2, "applied": 1}
        filtered = service.list_applications(
            session, ApplicationListQuery(status=ApplicationStatus.APPLIED), MUCH_LATER
        )
        assert filtered.total == 1
        assert [item.id for item in filtered.items] == [app_ids[0]]
        assert filtered.counts == {"applied": 1}  # counts over the filtered set


def test_list_uses_one_bounded_batch_projection(engine, session_factory) -> None:
    service, identity, _clock = make_service(engine)
    app_ids = _create_three_apps(session_factory, service, identity)
    # The bounded page (limit 2, newest first) holds app_ids[2] and app_ids[1].
    identity.resolutions[app_ids[1]] = FakeResolution(state="unlinked", title=None, employer=None)
    with session_factory() as session:
        out = service.list_applications(session, ApplicationListQuery(limit=2), MUCH_LATER)
        # Exactly one batch call, limited to the returned page.
        assert len(identity.projection_calls) == 1
        assert sorted(identity.projection_calls[0]) == sorted(item.id for item in out.items)
        assert len(identity.projection_calls[0]) == 2
        by_id = {item.id: item for item in out.items}
        # Lawful linked records carry minimal display fields; unlinked do not.
        linked = by_id[app_ids[2]]
        assert linked.identity_state == "resolved"
        assert linked.current_title == "Synthetic Role"
        assert linked.current_employer == "Example ApS"
        unlinked = by_id[app_ids[1]]
        assert unlinked.identity_state == "unlinked"
        assert unlinked.current_title is None
        assert unlinked.current_employer is None
        # Never any private text in list rows.
        assert all(item.notes_present is False for item in out.items)


def test_list_row_reflects_notes_presence_without_text(engine, session_factory) -> None:
    service, identity, _clock = make_service(engine)
    occ_id, handle = seed_occurrence(session_factory)
    app_id = create_app(session_factory, service, identity, handle, occ_id, canon_id=handle)
    with session_factory() as session:
        service.update_application(
            session, app_id, UpdateApplicationRequest(revision=1, notes="private note"), NOW
        )
    with session_factory() as session:
        out = service.list_applications(session, ApplicationListQuery(), NOW)
        assert out.items[0].notes_present is True
        assert "notes" not in type(out.items[0]).model_fields


# --- detail: history bounding ------------------------------------------------------


def test_history_serves_latest_bounded_page_and_retains_older_events(
    engine, session_factory
) -> None:
    service, identity, _clock = make_service(engine)
    occ_id, handle = seed_occurrence(session_factory)
    app_id = create_app(session_factory, service, identity, handle, occ_id, canon_id=handle)
    with session_factory() as session:
        for index in range(MAX_HISTORY + 50):
            session.add(
                ApplicationStatusEvent(
                    application_id=app_id,
                    from_status="preparing",
                    to_status="applied",
                    recorded_at=NOW + timedelta(minutes=index),
                )
            )
        session.commit()
    with session_factory() as session:
        detail = service.get_application(session, app_id, MUCH_LATER)
        assert len(detail.history) == MAX_HISTORY
        stamps = [event.recorded_at for event in detail.history]
        assert stamps == sorted(stamps)  # deterministic chronological order
        assert detail.history[-1].recorded_at == NOW + timedelta(minutes=MAX_HISTORY + 49)
        # Older events are retained in the table, never deleted by reads.
        total = session.execute(
            select(func.count())
            .select_from(ApplicationStatusEvent)
            .where(ApplicationStatusEvent.application_id == app_id)
        ).scalar_one()
        assert total == MAX_HISTORY + 51


def test_detail_suppresses_role_context_when_not_resolved(engine, session_factory) -> None:
    service, identity, _clock = make_service(engine)
    occ_id, handle = seed_occurrence(session_factory)
    app_id = create_app(session_factory, service, identity, handle, occ_id, canon_id=handle)
    identity.resolutions[app_id] = FakeResolution(state="unavailable", title=None, employer=None)
    identity.role_contexts[app_id] = RoleContextOut(title="Must Not Leak")
    with session_factory() as session:
        detail = service.get_application(session, app_id, NOW)
        assert detail.identity.state == "unavailable"
        assert detail.role_context is None  # fail closed even if the port served one


def test_get_unknown_application_is_not_found(engine, session_factory) -> None:
    service, _identity, _clock = make_service(engine)
    with session_factory() as session:
        with pytest.raises(ApplicationError) as exc:
            service.get_application(session, 999999, NOW)
        assert exc.value.code == "not_found"


# --- delete ------------------------------------------------------------------------


def test_delete_removes_record_draft_and_history(engine, session_factory) -> None:
    service, identity, _clock = make_service(engine)
    occ_id, handle = seed_occurrence(session_factory)
    app_id = create_app(session_factory, service, identity, handle, occ_id, canon_id=handle)
    with session_factory() as session:
        result = service.delete_application(
            session, app_id, DeleteApplicationRequest(revision=1, confirm=True)
        )
        assert result.deleted is True and result.id == app_id
        assert session.get(Application, app_id) is None
        assert session.get(ApplicationDraft, app_id) is None
        events = session.execute(
            select(func.count())
            .select_from(ApplicationStatusEvent)
            .where(ApplicationStatusEvent.application_id == app_id)
        ).scalar_one()
        assert events == 0
        # The catalog is untouched.
        assert session.get(SourceOccurrence, occ_id) is not None


def test_delete_requires_strict_confirm_and_current_revision(engine, session_factory) -> None:
    service, identity, _clock = make_service(engine)
    occ_id, handle = seed_occurrence(session_factory)
    app_id = create_app(session_factory, service, identity, handle, occ_id, canon_id=handle)
    with session_factory() as session:
        with pytest.raises(ApplicationError) as exc:
            service.delete_application(
                session, app_id, DeleteApplicationRequest(revision=1, confirm=False)
            )
        assert exc.value.code == "validation_error"
        with pytest.raises(ApplicationError) as exc:
            service.delete_application(
                session, app_id, DeleteApplicationRequest(revision=99, confirm=True)
            )
        assert exc.value.code == "stale_revision"
        assert session.get(Application, app_id) is not None


def test_delete_stays_possible_when_link_vanished(engine, session_factory) -> None:
    service, identity, _clock = make_service(engine)
    occ_id, handle = seed_occurrence(session_factory)
    app_id = create_app(session_factory, service, identity, handle, occ_id, canon_id=handle)
    with session_factory() as session:
        occurrence = session.get(SourceOccurrence, occ_id)
        assert occurrence is not None
        session.delete(occurrence)
        session.commit()
    identity.resolutions[app_id] = FakeResolution(state="unlinked", title=None, employer=None)
    with session_factory() as session:
        result = service.delete_application(
            session, app_id, DeleteApplicationRequest(revision=1, confirm=True)
        )
        assert result.deleted is True


# --- writer lock --------------------------------------------------------------------


def test_busy_writer_answers_writer_busy_while_reads_work(engine, session_factory) -> None:
    service, _identity, _clock = make_service(engine)
    lock = IngestionLock(engine)
    lock.acquire(reconcile=False)
    try:
        with session_factory() as session:
            with pytest.raises(ApplicationError) as exc:
                service.put_profile(session, CareerProfilePut(revision=1, display_name="Ada"))
            assert exc.value.code == "writer_busy"
            assert exc.value.status == 503
        # Reads keep working without the lock.
        with session_factory() as session:
            assert service.get_profile(session).revision == 1
    finally:
        lock.release()
    # After release, mutations work again.
    with session_factory() as session:
        out = service.put_profile(session, CareerProfilePut(revision=1, display_name="Ada"))
        assert out.revision == 2


def test_simultaneous_writers_serialize_on_revision(engine, session_factory) -> None:
    service, identity, _clock = make_service(engine)
    occ_id, handle = seed_occurrence(session_factory)
    app_id = create_app(session_factory, service, identity, handle, occ_id, canon_id=handle)
    with session_factory() as session:
        service.update_application(
            session, app_id, UpdateApplicationRequest(revision=1, notes="writer one"), NOW
        )
    with session_factory() as session:
        # A second writer holding the older token loses; nothing is overwritten.
        with pytest.raises(ApplicationError) as exc:
            service.update_application(
                session, app_id, UpdateApplicationRequest(revision=1, notes="writer two"), NOW
            )
        assert exc.value.code == "stale_revision"
    with session_factory() as session:
        app = session.get(Application, app_id)
        assert app is not None and app.notes == "writer one"


# --- privacy ------------------------------------------------------------------------


def test_no_private_text_in_logs_or_error_messages(engine, session_factory, caplog) -> None:
    service, identity, _clock = make_service(engine)
    secret_note = "SECRET-NOTE-7f3a9c"
    secret_cv = "SECRET-CV-9b2c41"
    occ_id, handle = seed_occurrence(session_factory)
    app_id = create_app(session_factory, service, identity, handle, occ_id, canon_id=handle)
    with caplog.at_level(logging.DEBUG):
        with session_factory() as session:
            service.update_application(
                session,
                app_id,
                UpdateApplicationRequest(
                    revision=1,
                    notes=secret_note,
                    draft=DraftPut(revision=1, cv_text=secret_cv),
                ),
                NOW,
            )
        with session_factory() as session:
            # A real change with a stale token is refused with a static message.
            with pytest.raises(ApplicationError) as exc:
                service.update_application(
                    session,
                    app_id,
                    UpdateApplicationRequest(revision=999, notes="SECRET-OTHER-51d8e2"),
                    NOW,
                )
            assert exc.value.code == "stale_revision"
            assert secret_note not in exc.value.message
            assert secret_cv not in exc.value.message
            assert "SECRET-OTHER-51d8e2" not in exc.value.message
    for record in caplog.records:
        message = record.getMessage()
        assert secret_note not in message
        assert secret_cv not in message
