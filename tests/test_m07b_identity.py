"""M07B task 04 identity tests: vacancy identity and retention through the REAL
catalog writer + partition planner (ADR 0004/0008/0010).

Covers: alias anchor capture, changed catalog anchors, merge then split,
ambiguity, retargeting between read and write, stale basis, erasure (direct
and retention purge), mixed hidden membership, private exclusions, closed
targets, batch row projection without N+1, and zero provider calls.

Synthetic fixtures only; no provider transport exists in these tests. Runs
against the disposable database pointed to by ROLERADAR_TEST_DATABASE_URL.
"""

from __future__ import annotations

from datetime import timedelta

import httpx
import pytest
from sqlalchemy import event, select
from sqlalchemy.engine import Engine

from roleradar.applications.contracts import ApplicationError
from roleradar.applications.identity import CatalogIdentity
from roleradar.applications.ports import ResolvedTarget
from roleradar.catalog.decisions import issue_basis, new_basis_key
from roleradar.catalog.planner import OccKey, reject_pair
from roleradar.catalog.retention import enforce_retention_policy
from roleradar.config import RetentionPolicy
from roleradar.domain import WorkMode
from roleradar.exclusion import PrivateExclusions
from roleradar.models import (
    Application,
    SourceOccurrence,
    SourcePolicy,
    Vacancy,
    VacancyAlias,
    VacancyClosureFact,
)
from tests.m07a_helpers import LATER, MC, NOW, UUID1, apply, make_sources, obs, source_cfg

URL_A = "https://acme-careers.example.com/jobs/101"
URL_B = "https://acme-careers.example.com/jobs/102"
URL_SHARED = "https://acme-careers.example.com/jobs/103"


# --- helpers -----------------------------------------------------------------


def make_identity(sources=None, exclusions=None) -> CatalogIdentity:
    return CatalogIdentity(sources if sources is not None else make_sources(), exclusions)


def occurrence_id(session_factory, source: str, external_id: str) -> int:
    with session_factory() as session:
        occ = session.execute(
            select(SourceOccurrence).where(
                SourceOccurrence.source_key == source,
                SourceOccurrence.external_id == external_id,
            )
        ).scalar_one()
        return occ.id


def vacancy_of(session_factory, source: str, external_id: str) -> int:
    with session_factory() as session:
        occ = session.execute(
            select(SourceOccurrence).where(
                SourceOccurrence.source_key == source,
                SourceOccurrence.external_id == external_id,
            )
        ).scalar_one()
        return occ.vacancy_id


def seed_single(
    session_factory,
    source: str = "freehire",
    external_id: str = "fh-1",
    title: str = "Backend Engineer",
    **kwargs,
) -> tuple[int, int]:
    """Seed one single-occurrence vacancy; return (occurrence_id, handle)."""
    apply(session_factory, source, [obs(external_id, title, **kwargs)])
    occ_id = occurrence_id(session_factory, source, external_id)
    with session_factory() as session:
        handle = session.get(SourceOccurrence, occ_id).vacancy_id
    return occ_id, handle


def make_application(
    session_factory,
    *,
    handle: int,
    anchor: int | None,
    status: str = "preparing",
    notes: str | None = None,
) -> Application:
    with session_factory() as session:
        app = Application(
            revision=1,
            status=status,
            status_updated_at=NOW,
            target_handle=handle,
            anchor_occurrence_id=anchor,
            identity_captured_at=NOW,
            notes=notes,
            created_at=NOW,
            updated_at=NOW,
        )
        session.add(app)
        session.commit()
        return app


def refresh_app(session_factory, app: Application) -> Application:
    with session_factory() as session:
        return session.get(Application, app.id)


def project_of(identity: CatalogIdentity, session_factory, session, app: Application):
    """Revalidate a fresh copy of the record (short-hand for long call sites)."""
    return identity.revalidate_target(session, refresh_app(session_factory, app), NOW)


def role_of(identity: CatalogIdentity, session_factory, session, app: Application):
    """Current role context of a fresh copy of the record."""
    return identity.current_role_context(session, refresh_app(session_factory, app), NOW)


def seed_mergeable_pair(session_factory) -> dict[str, int]:
    """ashby-teton UUID1 + a freehire mirror claiming the same upstream board
    key: the second apply merges them (the proven M07A merge trigger)."""
    apply(
        session_factory,
        "ashby-teton",
        [obs(UUID1, "Role A", listing_url=f"https://jobs.ashbyhq.com/teton/{UUID1}")],
        tier=0,
    )
    apply(
        session_factory,
        "freehire",
        [
            obs(
                "fh-x",
                "Role A (mirror)",
                upstream_source="ashby",
                upstream_external_id=f"teton:{UUID1}",
                listing_url=URL_A,
            )
        ],
    )
    with session_factory() as session:
        rows = {
            f"{o.source_key}:{o.external_id}": o.vacancy_id
            for o in session.execute(select(SourceOccurrence)).scalars()
        }
        assert len(set(rows.values())) == 1, rows
        alias = session.execute(select(VacancyAlias)).scalar_one()
        return {
            "merged": rows[f"ashby-teton:{UUID1}"],
            "alias_old": alias.old_vacancy_id,
            "alias_anchor": alias.anchor_occurrence_id,
            "ashby_occ": occurrence_id(session_factory, "ashby-teton", UUID1),
            "freehire_occ": occurrence_id(session_factory, "freehire", "fh-x"),
        }


def expected_handle_canon(session_factory, handle: int) -> int | None:
    """Test-side derivation of the canon a handle itself currently resolves
    to (active vacancy, or alias target following the alias anchor)."""
    with session_factory() as session:
        vac = session.get(Vacancy, handle)
        if vac is not None:
            return handle if vac.state.value == "active" else None
        alias = session.get(VacancyAlias, handle)
        if alias is None:
            return None
        target_id = alias.current_vacancy_id
        if alias.anchor_occurrence_id is not None:
            anchor = session.get(SourceOccurrence, alias.anchor_occurrence_id)
            if anchor is not None:
                target_id = anchor.vacancy_id
        if target_id is None:
            return None
        target = session.get(Vacancy, target_id)
        if target is None or target.state.value != "active":
            return None
        return target.id


def anchor_canon(session_factory, occurrence_id_value: int) -> int:
    with session_factory() as session:
        return session.get(SourceOccurrence, occurrence_id_value).vacancy_id


# --- creation context --------------------------------------------------------


def test_entry_context_resolved_issues_basis_and_role_context(session_factory) -> None:
    occ_id, handle = seed_single(
        session_factory,
        title="Backend Engineer",
        employer_label="Example ApS",
        location_text="Copenhagen",
        work_mode=WorkMode.HYBRID,
        listing_url="https://freehire.example/jobs/fh-1",
        apply_url="https://freehire.example/apply/fh-1",
    )
    identity = make_identity()
    with session_factory() as session:
        ctx = identity.entry_context(session, handle, NOW)
        assert ctx.handle == handle
        assert ctx.state == "resolved"
        assert ctx.basis and ctx.basis.startswith("v1.")
        assert ctx.reason == ""
        assert ctx.resumable_application_id is None
        assert ctx.conflict is False
        role = ctx.role_context
        assert role is not None
        assert role.title == "Backend Engineer"
        assert role.employer_label == "Example ApS"
        assert role.work_mode == "hybrid"
        assert role.availability_state == "active"
        assert role.availability_reason == "discoverable_occurrence"
        assert len(role.occurrences) == 1
        attr = role.occurrences[0]
        assert attr.source_key == "freehire"
        assert attr.source_name == "Freehire"
        assert attr.listing_url == "https://freehire.example/jobs/fh-1"
        assert attr.apply_url == "https://freehire.example/apply/fh-1"
        assert attr.listing_url != attr.apply_url
        assert attr.observed_at == NOW

        # The issued basis resolves back to the exact target.
        basis = identity.issue_creation_basis(session, handle, NOW)
        assert basis is not None
        target = identity.resolve_creation(session, handle, basis, NOW)
        assert isinstance(target, ResolvedTarget)
        assert target.handle == handle
        assert target.current_vacancy_id == handle
        assert target.anchor_occurrence_id == occ_id
        assert target.member_ids == (occ_id,)


def test_entry_context_unknown_handle_is_missing(session_factory) -> None:
    identity = make_identity()
    with session_factory() as session:
        ctx = identity.entry_context(session, 999999, NOW)
        assert ctx.state == "missing"
        assert ctx.basis is None
        assert ctx.role_context is None
        assert ctx.resumable_application_id is None
        assert ctx.conflict is False
        assert "999999" not in ctx.reason
        assert identity.issue_creation_basis(session, 999999, NOW) is None
        # Write-time revalidation of a forged basis for the unknown handle.
        forged = issue_basis(
            identity._key,
            {
                "v": 1,
                "kind": "application_create",
                "handle": 999999,
                "canon": 999999,
                "members": [1],
                "anchor": 1,
                "scope": "x",
            },
        )
        with pytest.raises(ApplicationError) as excinfo:
            identity.resolve_creation(session, 999999, forged, NOW)
        assert excinfo.value.code == "not_found"


def test_alias_creation_captures_the_alias_own_anchor(session_factory) -> None:
    rows = seed_mergeable_pair(session_factory)
    identity = make_identity()
    with session_factory() as session:
        alias = session.get(VacancyAlias, rows["alias_old"])
        assert alias is not None
        assert alias.anchor_occurrence_id == rows["freehire_occ"]
        # Entry through the absorbed (alias) handle resolves to the merged canon.
        ctx = identity.entry_context(session, rows["alias_old"], NOW)
        assert ctx.state == "resolved"
        assert ctx.basis is not None
        target = identity.resolve_creation(session, rows["alias_old"], ctx.basis, NOW)
        # The exact requested handle is kept distinct from the resolved canon...
        assert target.handle == rows["alias_old"]
        assert target.current_vacancy_id == rows["merged"]
        assert target.current_vacancy_id != target.handle
        # ...and the captured anchor is the ALIAS'S OWN lawful anchor.
        assert target.anchor_occurrence_id == rows["freehire_occ"]
        assert target.member_ids == tuple(sorted([rows["ashby_occ"], rows["freehire_occ"]]))


def test_ambiguous_alias_blocks_creation_and_projects_ambiguous(session_factory) -> None:
    rows = seed_mergeable_pair(session_factory)
    with session_factory() as session:
        alias = session.get(VacancyAlias, rows["alias_old"])
        alias.state = "review_needed"
        session.commit()
    identity = make_identity()
    app = make_application(session_factory, handle=rows["alias_old"], anchor=rows["freehire_occ"])
    with session_factory() as session:
        ctx = identity.entry_context(session, rows["alias_old"], NOW)
        assert ctx.state == "ambiguous"
        assert ctx.basis is None
        assert ctx.role_context is None
        assert identity.issue_creation_basis(session, rows["alias_old"], NOW) is None
        forged = issue_basis(
            identity._key,
            {
                "v": 1,
                "kind": "application_create",
                "handle": rows["alias_old"],
                "canon": rows["merged"],
                "members": [rows["freehire_occ"]],
                "anchor": rows["freehire_occ"],
                "scope": "x",
            },
        )
        with pytest.raises(ApplicationError) as excinfo:
            identity.resolve_creation(session, rows["alias_old"], forged, NOW)
        assert excinfo.value.code == "ambiguous_target"
        # An existing record via the ambiguous alias projects ambiguous too.
        proj = project_of(identity, session_factory, session, app)
        assert proj.state == "ambiguous"
        assert proj.basis is None
        assert proj.current_vacancy_id is None
        assert role_of(identity, session_factory, session, app) is None


def test_changed_catalog_anchor_never_replaces_the_captured_anchor(session_factory) -> None:
    # One group of two occurrences linked by a canonical URL.
    apply(session_factory, "freehire", [obs("fh-a", "Role", listing_url=URL_SHARED)])
    apply(session_factory, "jobicy", [obs("jc-a", "Role", listing_url=URL_SHARED)])
    fh_occ = occurrence_id(session_factory, "freehire", "fh-a")
    jc_occ = occurrence_id(session_factory, "jobicy", "jc-a")
    with session_factory() as session:
        group = session.get(SourceOccurrence, fh_occ).vacancy_id
        assert session.get(SourceOccurrence, jc_occ).vacancy_id == group
        vac = session.get(Vacancy, group)
        assert vac.anchor_occurrence_id == fh_occ
    app = make_application(session_factory, handle=group, anchor=fh_occ)
    # A replan moves the CATALOG anchor to the other member (simulated by a
    # direct update; the planner can legitimately do this on reconcile).
    with session_factory() as session:
        vac = session.get(Vacancy, group)
        vac.anchor_occurrence_id = jc_occ
        session.commit()
    identity = make_identity()
    with session_factory() as session:
        proj = project_of(identity, session_factory, session, app)
        assert proj.state == "resolved"
        # The captured anchor is followed; the later catalog anchor never
        # replaces it.
        assert proj.anchor_occurrence_id == fh_occ
        assert proj.current_vacancy_id == group
        assert proj.basis is not None


# --- merge, split, conflict, stale -------------------------------------------


def test_merge_then_split_preserves_distinct_records(session_factory) -> None:
    # Two SEPARATE vacancies first (the freehire mirror does not yet claim the
    # upstream board key).
    apply(session_factory, "freehire", [obs("fh-m", "Role M", listing_url=URL_A)])
    apply(
        session_factory,
        "ashby-teton",
        [obs(UUID1, "Role M", listing_url=f"https://jobs.ashbyhq.com/teton/{UUID1}")],
        tier=0,
    )
    fh_occ = occurrence_id(session_factory, "freehire", "fh-m")
    ash_occ = occurrence_id(session_factory, "ashby-teton", UUID1)
    fh_handle = vacancy_of(session_factory, "freehire", "fh-m")
    ash_handle = vacancy_of(session_factory, "ashby-teton", UUID1)
    assert fh_handle != ash_handle
    app1 = make_application(session_factory, handle=fh_handle, anchor=fh_occ)
    app2 = make_application(session_factory, handle=ash_handle, anchor=ash_occ)
    identity = make_identity()

    # Merge: the freehire mirror now claims the ashby board key.
    apply(
        session_factory,
        "freehire",
        [
            obs(
                "fh-m",
                "Role M",
                listing_url=URL_A,
                upstream_source="ashby",
                upstream_external_id=f"teton:{UUID1}",
            )
        ],
    )
    with session_factory() as session:
        assert (
            session.get(SourceOccurrence, fh_occ).vacancy_id
            == session.get(SourceOccurrence, ash_occ).vacancy_id
        )
        merged = session.get(SourceOccurrence, fh_occ).vacancy_id

    # Both records still exist and now resolve to ONE current target: conflict,
    # never an auto-merge.
    with session_factory() as session:
        a1 = refresh_app(session_factory, app1)
        a2 = refresh_app(session_factory, app2)
        p1 = identity.revalidate_target(session, a1, NOW)
        p2 = identity.revalidate_target(session, a2, NOW)
        assert p1.state == "conflict"
        assert p2.state == "conflict"
        assert p1.current_vacancy_id == merged
        assert p2.current_vacancy_id == merged
        assert p1.basis is None and p2.basis is None
        ctx = identity.entry_context(session, merged, NOW)
        assert ctx.state == "conflict"
        assert ctx.conflict is True
        assert ctx.basis is None
        assert ctx.resumable_application_id is None
        target = identity.resolve_creation(
            session, merged, identity.issue_creation_basis(session, merged, NOW), NOW
        )
        with pytest.raises(ApplicationError) as excinfo:
            identity.find_resumable(session, target, NOW)
        assert excinfo.value.code == "conflict"

    # Split the pair apart again with the real planner.
    with session_factory() as session:
        reject_pair(session, OccKey("freehire", "fh-m"), OccKey("ashby-teton", UUID1), MC, LATER)
        session.commit()
    with session_factory() as session:
        assert (
            session.get(SourceOccurrence, fh_occ).vacancy_id
            != session.get(SourceOccurrence, ash_occ).vacancy_id
        )

    # After the split each record follows its own captured anchor; the records
    # stay distinct and no conflict remains.
    with session_factory() as session:
        a1 = refresh_app(session_factory, app1)
        a2 = refresh_app(session_factory, app2)
        assert a1.id != a2.id
        p1 = identity.revalidate_target(session, a1, NOW)
        p2 = identity.revalidate_target(session, a2, NOW)
        assert p1.state != "conflict"
        assert p2.state != "conflict"
        assert p1.current_vacancy_id != p2.current_vacancy_id
        for app, proj, occ in ((a1, p1, fh_occ), (a2, p2, ash_occ)):
            assert proj.current_vacancy_id == anchor_canon(session_factory, occ)
            handle_canon = expected_handle_canon(session_factory, app.target_handle)
            expected = "resolved" if handle_canon == proj.current_vacancy_id else "stale"
            assert proj.state == expected


def test_split_projects_stale_when_handle_and_anchor_diverge(session_factory) -> None:
    # One group of two occurrences linked by a canonical URL; the group handle
    # keeps its own anchor's branch on split.
    apply(session_factory, "freehire", [obs("fh-s", "Split Role", listing_url=URL_SHARED)])
    apply(
        session_factory,
        "jobicy",
        [obs("jc-s", "Split Role", listing_url=URL_SHARED, work_mode=WorkMode.REMOTE)],
    )
    fh_occ = occurrence_id(session_factory, "freehire", "fh-s")
    jc_occ = occurrence_id(session_factory, "jobicy", "jc-s")
    with session_factory() as session:
        group = session.get(SourceOccurrence, fh_occ).vacancy_id
        assert session.get(SourceOccurrence, jc_occ).vacancy_id == group
        assert session.get(Vacancy, group).anchor_occurrence_id == fh_occ
    app_ok = make_application(session_factory, handle=group, anchor=fh_occ)
    app_diverged = make_application(session_factory, handle=group, anchor=jc_occ)
    identity = make_identity()
    # While merged, both records resolve to the one group: conflict.
    with session_factory() as session:
        assert project_of(identity, session_factory, session, app_ok).state == "conflict"
        assert project_of(identity, session_factory, session, app_diverged).state == "conflict"
    # Split: the handle keeps the fh-s branch; the jc-s anchor moves away.
    with session_factory() as session:
        reject_pair(session, OccKey("freehire", "fh-s"), OccKey("jobicy", "jc-s"), MC, LATER)
        session.commit()
    with session_factory() as session:
        assert session.get(SourceOccurrence, fh_occ).vacancy_id == group
        assert session.get(SourceOccurrence, jc_occ).vacancy_id != group
        p_ok = project_of(identity, session_factory, session, app_ok)
        assert p_ok.state == "resolved"
        assert p_ok.current_vacancy_id == group
        assert p_ok.basis is not None
        p_div = project_of(identity, session_factory, session, app_diverged)
        # The record still follows its captured anchor (reported), but the
        # original handle no longer identifies that canon: stale, no basis.
        assert p_div.state == "stale"
        assert p_div.current_vacancy_id == anchor_canon(session_factory, jc_occ)
        assert p_div.current_vacancy_id != group
        assert p_div.anchor_occurrence_id == jc_occ
        assert p_div.basis is None
        # The role context remains a lawful read projection of the followed canon.
        role = role_of(identity, session_factory, session, app_diverged)
        assert role is not None
        assert role.title == "Split Role"


# --- retargeting and stale basis between read and write -----------------------


def test_membership_change_between_issuance_and_write_stales_basis(session_factory) -> None:
    occ_id, handle = seed_single(session_factory, listing_url=URL_A)
    identity = make_identity()
    with session_factory() as session:
        basis = identity.issue_creation_basis(session, handle, NOW)
        assert basis is not None
    # A second occurrence joins the group before the write.
    apply(session_factory, "jobicy", [obs("jc-r", "Role", listing_url=URL_A)])
    with session_factory() as session:
        assert (
            session.get(SourceOccurrence, occ_id).vacancy_id
            == session.get(
                SourceOccurrence, occurrence_id(session_factory, "jobicy", "jc-r")
            ).vacancy_id
        )
        with pytest.raises(ApplicationError) as excinfo:
            identity.resolve_creation(session, handle, basis, NOW)
        assert excinfo.value.code == "stale_basis"
        # A fresh read issues a basis that validates.
        fresh = identity.issue_creation_basis(session, handle, NOW)
        target = identity.resolve_creation(session, handle, fresh, NOW)
        assert len(target.member_ids) == 2


def test_anchor_change_between_issuance_and_write_is_stale_target(session_factory) -> None:
    apply(session_factory, "freehire", [obs("fh-a2", "Role", listing_url=URL_SHARED)])
    apply(session_factory, "jobicy", [obs("jc-a2", "Role", listing_url=URL_SHARED)])
    fh_occ = occurrence_id(session_factory, "freehire", "fh-a2")
    jc_occ = occurrence_id(session_factory, "jobicy", "jc-a2")
    with session_factory() as session:
        handle = session.get(SourceOccurrence, fh_occ).vacancy_id
    identity = make_identity()
    with session_factory() as session:
        basis = identity.issue_creation_basis(session, handle, NOW)
        assert basis is not None
        # The catalog anchor moves to the other member before the write.
        vac = session.get(Vacancy, handle)
        vac.anchor_occurrence_id = jc_occ
        session.commit()
        with pytest.raises(ApplicationError) as excinfo:
            identity.resolve_creation(session, handle, basis, NOW)
        assert excinfo.value.code == "stale_target"


def test_scope_change_between_issuance_and_write_stales_basis(session_factory) -> None:
    _occ_id, handle = seed_single(session_factory, listing_url=URL_A)
    identity = make_identity()
    with session_factory() as session:
        basis = identity.issue_creation_basis(session, handle, NOW)
        assert basis is not None
        # The retention scope changes (an unrelated source becomes restricted)
        # before the write; the basis was bound to the old scope.
        session.add(
            SourcePolicy(
                source_key="ashby-teton",
                policy={"remove_expired": True},
                updated_at=NOW,
            )
        )
        session.commit()
        with pytest.raises(ApplicationError) as excinfo:
            identity.resolve_creation(session, handle, basis, NOW)
        assert excinfo.value.code == "stale_basis"


def test_foreign_tampered_and_wrong_target_bases_are_rejected(session_factory) -> None:
    occ_id, handle = seed_single(session_factory, listing_url=URL_A)
    identity = make_identity()
    with session_factory() as session:
        basis = identity.issue_creation_basis(session, handle, NOW)
        assert basis is not None
        # Garbage input: typed stale, and the input is never echoed.
        with pytest.raises(ApplicationError) as excinfo:
            identity.resolve_creation(session, handle, "SECRET-INPUT-123", NOW)
        assert excinfo.value.code == "stale_basis"
        assert "SECRET-INPUT-123" not in excinfo.value.message
        # A foreign-key token (e.g. an M07A review basis from another process).
        foreign = issue_basis(new_basis_key(), {"v": 1, "kind": "vacancy", "handle": handle})
        with pytest.raises(ApplicationError) as excinfo:
            identity.resolve_creation(session, handle, foreign, NOW)
        assert excinfo.value.code == "stale_basis"
        # A wrong-kind token signed with the right key (M07A review kind).
        wrong_kind = issue_basis(identity._key, {"v": 1, "kind": "vacancy", "handle": handle})
        with pytest.raises(ApplicationError) as excinfo:
            identity.resolve_creation(session, handle, wrong_kind, NOW)
        assert excinfo.value.code == "stale_basis"
        # A valid basis presented for a different handle.
        _other_occ, other_handle = seed_single(
            session_factory, external_id="fh-2", listing_url=URL_B
        )
        with pytest.raises(ApplicationError) as excinfo:
            identity.resolve_creation(session, other_handle, basis, NOW)
        assert excinfo.value.code == "stale_basis"
        # A creation basis is not a first-submission basis.
        app = make_application(session_factory, handle=handle, anchor=occ_id)
        with pytest.raises(ApplicationError) as excinfo:
            identity.validate_target_basis(session, refresh_app(session_factory, app), basis, NOW)
        assert excinfo.value.code == "stale_basis"


# --- erasure and unlinked records ---------------------------------------------


def test_erasure_unlinks_the_record_without_payload_escape(session_factory) -> None:
    apply(session_factory, "freehire", [obs("fh-e1", "Backend Engineer", listing_url=URL_A)])
    apply(session_factory, "jobicy", [obs("jc-e1", "Backend Engineer", listing_url=URL_A)])
    fh_occ = occurrence_id(session_factory, "freehire", "fh-e1")
    handle = vacancy_of(session_factory, "freehire", "fh-e1")
    app = make_application(
        session_factory, handle=handle, anchor=fh_occ, notes="Owner note survives."
    )
    identity = make_identity()
    with session_factory() as session:
        assert project_of(identity, session_factory, session, app).state == "resolved"
    # Required erasure removes the captured occurrence; the FK clears the
    # pointer in the same transaction without losing the owner's record.
    with session_factory() as session:
        occ = session.get(SourceOccurrence, fh_occ)
        session.delete(occ)
        session.commit()
    with session_factory() as session:
        app = refresh_app(session_factory, app)
        assert app.anchor_occurrence_id is None
        assert app.notes == "Owner note survives."
        proj = identity.revalidate_target(session, app, NOW)
        assert proj.state == "unlinked"
        assert proj.current_vacancy_id is None
        assert proj.anchor_occurrence_id is None
        assert proj.basis is None
        assert identity.current_role_context(session, app, NOW) is None
        # No job payload escapes in the unlinked response.
        payload = proj.model_dump_json()
        assert "Backend Engineer" not in payload
        assert "http" not in payload
        assert "freehire" not in payload
        rows = identity.project_application_rows(session, [app], NOW)
        assert rows[app.id] == ("unlinked", None, None)
        # The handle itself still resolves (the other member survives), but the
        # erased record is NOT resumed: no guessed re-link.
        ctx = identity.entry_context(session, handle, NOW)
        assert ctx.state == "resolved"
        assert ctx.resumable_application_id is None


def test_retention_purge_erasure_path_unlinks(session_factory) -> None:
    sources = make_sources()
    apply(
        session_factory,
        "himalayas",
        [
            obs(
                "hm-1",
                "Expired Role",
                listing_url="https://himalayas.example/jobs/hm-1",
                expires_at=NOW - timedelta(days=1),
                expires_at_precision="second",
            )
        ],
    )
    occ_id = occurrence_id(session_factory, "himalayas", "hm-1")
    handle = vacancy_of(session_factory, "himalayas", "hm-1")
    app = make_application(session_factory, handle=handle, anchor=occ_id)
    identity = make_identity(sources)
    with session_factory() as session:
        enforce_retention_policy(
            session, "himalayas", RetentionPolicy(remove_expired=True), LATER, matching=MC
        )
        session.commit()
    with session_factory() as session:
        app = refresh_app(session_factory, app)
        assert app.anchor_occurrence_id is None
        proj = identity.revalidate_target(session, app, NOW)
        assert proj.state in ("unlinked", "missing")
        assert proj.basis is None
        assert identity.current_role_context(session, app, NOW) is None


def test_content_free_handle_cannot_start_an_application(session_factory) -> None:
    sources = make_sources()
    apply(
        session_factory,
        "himalayas",
        [
            obs(
                "hm-2",
                "Expired Role",
                listing_url="https://himalayas.example/jobs/hm-2",
                expires_at=NOW - timedelta(days=1),
                expires_at_precision="second",
            )
        ],
    )
    handle = vacancy_of(session_factory, "himalayas", "hm-2")
    with session_factory() as session:
        enforce_retention_policy(
            session, "himalayas", RetentionPolicy(remove_expired=True), LATER, matching=MC
        )
        session.commit()
        vac = session.get(Vacancy, handle)
        assert vac is not None and vac.state.value == "content_free"
    identity = make_identity(sources)
    with session_factory() as session:
        ctx = identity.entry_context(session, handle, NOW)
        assert ctx.state == "unlinked"
        assert ctx.basis is None
        assert ctx.role_context is None
        assert identity.issue_creation_basis(session, handle, NOW) is None
        forged = issue_basis(
            identity._key,
            {
                "v": 1,
                "kind": "application_create",
                "handle": handle,
                "canon": handle,
                "members": [1],
                "anchor": 1,
                "scope": "x",
            },
        )
        with pytest.raises(ApplicationError) as excinfo:
            identity.resolve_creation(session, handle, forged, NOW)
        assert excinfo.value.code == "stale_target"


# --- retention visibility ------------------------------------------------------


def test_mixed_hidden_membership_suspends_then_settles(session_factory) -> None:
    # jobicy becomes a remove_expired source; its occurrence's provider expiry
    # has elapsed but the purge has not run yet.
    sources = make_sources(jobicy=source_cfg("jobicy", remove_expired=True))
    apply(session_factory, "freehire", [obs("fh-h", "Hybrid Role", listing_url=URL_SHARED)])
    apply(
        session_factory,
        "jobicy",
        [
            obs(
                "jc-h",
                "Hybrid Role",
                listing_url=URL_SHARED,
                expires_at=NOW - timedelta(days=1),
                expires_at_precision="second",
            )
        ],
    )
    fh_occ = occurrence_id(session_factory, "freehire", "fh-h")
    jc_occ = occurrence_id(session_factory, "jobicy", "jc-h")
    with session_factory() as session:
        handle = session.get(SourceOccurrence, fh_occ).vacancy_id
        assert session.get(SourceOccurrence, jc_occ).vacancy_id == handle
    app = make_application(session_factory, handle=handle, anchor=fh_occ)
    identity = make_identity(sources)
    with session_factory() as session:
        # Membership currently depends on a retention-hidden occurrence:
        # suspended, no content exposed.
        ctx = identity.entry_context(session, handle, NOW)
        assert ctx.state == "unavailable"
        assert ctx.basis is None
        assert ctx.role_context is None
        proj = project_of(identity, session_factory, session, app)
        assert proj.state == "unavailable"
        assert proj.current_vacancy_id is None
        assert proj.basis is None
        assert role_of(identity, session_factory, session, app) is None
        # The purge + replan settles membership; the target resolves again.
        enforce_retention_policy(
            session, "jobicy", RetentionPolicy(remove_expired=True), LATER, matching=MC
        )
        session.commit()
    with session_factory() as session:
        assert session.get(SourceOccurrence, jc_occ) is None
        proj = project_of(identity, session_factory, session, app)
        assert proj.state == "resolved"
        assert proj.current_vacancy_id == handle
        assert proj.basis is not None
        role = role_of(identity, session_factory, session, app)
        assert role is not None
        assert role.title == "Hybrid Role"
        assert [o.source_key for o in role.occurrences] == ["freehire"]


# --- private exclusions (M09) ---------------------------------------------------


def test_private_exclusions_withhold_targets_whole(session_factory) -> None:
    fh_occ, fh_handle = seed_single(
        session_factory, external_id="fh-p", title="Withheld Role", listing_url=URL_A
    )
    _jc_occ, jc_handle = seed_single(
        session_factory,
        source="jobicy",
        external_id="jc-p",
        title="Visible Role",
        listing_url=URL_B,
    )
    # A merged vacancy with one excluded member is withheld WHOLE (fail closed).
    apply(session_factory, "freehire", [obs("fh-m2", "Mixed", listing_url=URL_SHARED)])
    apply(session_factory, "jobicy", [obs("jc-m2", "Mixed", listing_url=URL_SHARED)])
    mixed_handle = vacancy_of(session_factory, "freehire", "fh-m2")
    exclusions = PrivateExclusions(namespaces=frozenset({"freehire"}), matching=MC)
    identity = make_identity(exclusions=exclusions)
    app = make_application(session_factory, handle=fh_handle, anchor=fh_occ)
    with session_factory() as session:
        ctx = identity.entry_context(session, fh_handle, NOW)
        assert ctx.state == "unavailable"
        assert ctx.basis is None
        assert ctx.role_context is None
        assert "withheld" in ctx.reason
        assert identity.issue_creation_basis(session, fh_handle, NOW) is None
        # The merged vacancy is withheld whole even though jobicy is permitted.
        mixed_ctx = identity.entry_context(session, mixed_handle, NOW)
        assert mixed_ctx.state == "unavailable"
        assert mixed_ctx.role_context is None
        # An unaffected vacancy behaves completely normally.
        ok_ctx = identity.entry_context(session, jc_handle, NOW)
        assert ok_ctx.state == "resolved"
        assert ok_ctx.role_context is not None
        assert ok_ctx.role_context.title == "Visible Role"
        # An existing record on a withheld target exposes no association.
        proj = project_of(identity, session_factory, session, app)
        assert proj.state == "unavailable"
        assert proj.current_vacancy_id is None
        assert proj.basis is None
        assert role_of(identity, session_factory, session, app) is None
        rows = identity.project_application_rows(session, [refresh_app(session_factory, app)], NOW)
        assert rows[app.id] == ("unavailable", None, None)
        # Write-time revalidation refuses the withheld target.
        forged = issue_basis(
            identity._key,
            {
                "v": 1,
                "kind": "application_create",
                "handle": fh_handle,
                "canon": fh_handle,
                "members": [fh_occ],
                "anchor": fh_occ,
                "scope": "x",
            },
        )
        with pytest.raises(ApplicationError) as excinfo:
            identity.resolve_creation(session, fh_handle, forged, NOW)
        assert excinfo.value.code == "unavailable"


# --- closed targets -------------------------------------------------------------


def test_closed_target_projects_availability_not_identity_state(session_factory) -> None:
    occ_id, handle = seed_single(session_factory, title="Closed Role", listing_url=URL_A)
    with session_factory() as session:
        session.add(
            VacancyClosureFact(
                vacancy_id=handle,
                source_key="jobicy",
                rule="synthetic_closure",
                attested_at=NOW,
                received_at=NOW,
                created_at=NOW,
            )
        )
        session.commit()
    app = make_application(session_factory, handle=handle, anchor=occ_id)
    identity = make_identity()
    with session_factory() as session:
        # The anchor survives: identity stays resolved; closure shows through
        # the availability projection only.
        proj = project_of(identity, session_factory, session, app)
        assert proj.state == "resolved"
        role = role_of(identity, session_factory, session, app)
        assert role is not None
        assert role.availability_state == "canonical_closed"
        assert role.availability_reason == "authoritative_vacancy_closure"


# --- resume and first-submission basis ------------------------------------------


def test_find_resumable_none_one_and_conflict(session_factory) -> None:
    occ_id, handle = seed_single(session_factory, listing_url=URL_A)
    identity = make_identity()
    with session_factory() as session:
        basis = identity.issue_creation_basis(session, handle, NOW)
        target = identity.resolve_creation(session, handle, basis, NOW)
        assert identity.find_resumable(session, target, NOW) is None
        ctx = identity.entry_context(session, handle, NOW)
        assert ctx.resumable_application_id is None
        assert ctx.conflict is False
    app1 = make_application(session_factory, handle=handle, anchor=occ_id)
    with session_factory() as session:
        assert identity.find_resumable(session, target, NOW).id == app1.id
        ctx = identity.entry_context(session, handle, NOW)
        assert ctx.state == "resolved"
        assert ctx.resumable_application_id == app1.id
        assert ctx.conflict is False
        assert ctx.basis is not None
    make_application(session_factory, handle=handle, anchor=occ_id)
    with session_factory() as session:
        with pytest.raises(ApplicationError) as excinfo:
            identity.find_resumable(session, target, NOW)
        assert excinfo.value.code == "conflict"
        ctx = identity.entry_context(session, handle, NOW)
        assert ctx.state == "conflict"
        assert ctx.conflict is True
        assert ctx.resumable_application_id is None
        assert ctx.basis is None
        assert ctx.role_context is None


def test_validate_target_basis_roundtrip_and_staleness(session_factory) -> None:
    occ_id, handle = seed_single(session_factory, listing_url=URL_A)
    app = make_application(session_factory, handle=handle, anchor=occ_id)
    identity = make_identity()
    with session_factory() as session:
        app = refresh_app(session_factory, app)
        proj = identity.revalidate_target(session, app, NOW)
        assert proj.state == "resolved"
        assert proj.basis is not None
        # Roundtrip: the same basis revalidates under the writer lock.
        checked = identity.validate_target_basis(session, app, proj.basis, NOW)
        assert checked.state == "resolved"
        assert checked.basis == proj.basis  # deterministic re-issuance
        # Membership change between issuance and write: stale basis.
        apply(session_factory, "jobicy", [obs("jc-v", "Role", listing_url=URL_A)])
        with pytest.raises(ApplicationError) as excinfo:
            identity.validate_target_basis(
                session, refresh_app(session_factory, app), proj.basis, NOW
            )
        assert excinfo.value.code == "stale_basis"
        # A fresh basis validates again.
        fresh = project_of(identity, session_factory, session, app)
        assert (
            identity.validate_target_basis(
                session, refresh_app(session_factory, app), fresh.basis, NOW
            ).state
            == "resolved"
        )
        # Scope change: stale basis.
        session.add(
            SourcePolicy(source_key="ashby-teton", policy={"remove_expired": True}, updated_at=NOW)
        )
        session.commit()
        with pytest.raises(ApplicationError) as excinfo:
            identity.validate_target_basis(
                session, refresh_app(session_factory, app), fresh.basis, NOW
            )
        assert excinfo.value.code == "stale_basis"


def test_validate_target_basis_rejects_changed_identity(session_factory) -> None:
    occ_id, handle = seed_single(session_factory, listing_url=URL_A)
    app = make_application(session_factory, handle=handle, anchor=occ_id)
    identity = make_identity()
    with session_factory() as session:
        app = refresh_app(session_factory, app)
        basis = identity.revalidate_target(session, app, NOW).basis
        assert basis is not None
        # Erasure between issuance and write: the target no longer resolves.
        occ = session.get(SourceOccurrence, occ_id)
        session.delete(occ)
        session.commit()
        with pytest.raises(ApplicationError) as excinfo:
            identity.validate_target_basis(session, refresh_app(session_factory, app), basis, NOW)
        assert excinfo.value.code == "stale_target"


# --- batch row projection --------------------------------------------------------


@pytest.fixture()
def query_counter(engine: Engine):
    counts = {"n": 0}

    def count(conn, cursor, statement, parameters, context, executemany) -> None:
        counts["n"] += 1

    event.listen(engine, "before_cursor_execute", count)
    yield counts
    event.remove(engine, "before_cursor_execute", count)


def test_project_application_rows_states_and_titles(session_factory) -> None:
    occ1, h1 = seed_single(
        session_factory, external_id="fh-r1", title="Role One", listing_url=URL_A
    )
    occ2, h2 = seed_single(
        session_factory,
        source="jobicy",
        external_id="jc-r2",
        title="Role Two",
        listing_url=URL_B,
    )
    app1 = make_application(session_factory, handle=h1, anchor=occ1)
    app2 = make_application(session_factory, handle=h2, anchor=occ2)
    # An unlinked record (anchor erased).
    occ3, h3 = seed_single(
        session_factory, external_id="fh-r3", title="Role Three", listing_url=URL_SHARED
    )
    app3 = make_application(session_factory, handle=h3, anchor=occ3)
    with session_factory() as session:
        session.delete(session.get(SourceOccurrence, occ3))
        session.commit()
    identity = make_identity()
    with session_factory() as session:
        apps = [
            refresh_app(session_factory, app1),
            refresh_app(session_factory, app2),
            refresh_app(session_factory, app3),
        ]
        rows = identity.project_application_rows(session, apps, NOW)
        assert rows[app1.id] == ("resolved", "Role One", None)
        assert rows[app2.id] == ("resolved", "Role Two", None)
        assert rows[app3.id] == ("unlinked", None, None)
        assert identity.project_application_rows(session, [], NOW) == {}


def test_project_application_rows_sees_out_of_page_conflicts(session_factory) -> None:
    occ_id, handle = seed_single(session_factory, listing_url=URL_A)
    app1 = make_application(session_factory, handle=handle, anchor=occ_id)
    app2 = make_application(session_factory, handle=handle, anchor=occ_id)
    identity = make_identity()
    with session_factory() as session:
        # Page contains only app1; app2 is out of page but shares the target.
        rows = identity.project_application_rows(session, [refresh_app(session_factory, app1)], NOW)
        assert rows[app1.id][0] == "conflict"
        assert rows[app1.id][1] == "Backend Engineer"
        rows_both = identity.project_application_rows(
            session, [refresh_app(session_factory, app1), refresh_app(session_factory, app2)], NOW
        )
        assert rows_both[app1.id][0] == "conflict"
        assert rows_both[app2.id][0] == "conflict"


def test_project_application_rows_avoids_n_plus_one(
    session_factory, query_counter, engine: Engine
) -> None:
    apps = []
    for i in range(6):
        occ, handle = seed_single(
            session_factory,
            external_id=f"fh-n{i}",
            title=f"Role {i}",
            listing_url=f"https://acme-careers.example.com/jobs/{200 + i}",
        )
        apps.append(make_application(session_factory, handle=handle, anchor=occ))
    identity = make_identity()
    with session_factory() as session:
        full = [refresh_app(session_factory, a) for a in apps]
        query_counter["n"] = 0
        identity.project_application_rows(session, full, NOW)
        full_count = query_counter["n"]
        query_counter["n"] = 0
        identity.project_application_rows(session, full[:1], NOW)
        single_count = query_counter["n"]
        # A fixed number of queries per call — never per row.
        assert full_count == single_count
        assert full_count <= 12


# --- zero provider calls ---------------------------------------------------------


def test_zero_provider_calls(session_factory, monkeypatch) -> None:
    def fail(*args, **kwargs):
        raise AssertionError("provider HTTP must never be used by the identity port")

    monkeypatch.setattr(httpx.Client, "send", fail)
    monkeypatch.setattr(httpx.AsyncClient, "send", fail)
    occ_id, handle = seed_single(session_factory, listing_url=URL_A)
    app = make_application(session_factory, handle=handle, anchor=occ_id)
    identity = make_identity()
    with session_factory() as session:
        app = refresh_app(session_factory, app)
        ctx = identity.entry_context(session, handle, NOW)
        assert ctx.state == "resolved"
        basis = identity.issue_creation_basis(session, handle, NOW)
        target = identity.resolve_creation(session, handle, basis, NOW)
        identity.find_resumable(session, target, NOW)
        identity.revalidate_target(session, app, NOW)
        identity.current_role_context(session, app, NOW)
        identity.project_application_rows(session, [app], NOW)
        identity.validate_target_basis(
            session, app, identity.revalidate_target(session, app, NOW).basis, NOW
        )
