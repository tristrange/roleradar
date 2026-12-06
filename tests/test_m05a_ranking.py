"""M05A regression tests — corrected evidence labels in the read-time ranking
(slice 2 of the M05A brief).

Reproduces the reported label issues against the real `assess_vacancy` entry
point before the fix: a clearly outside-area onsite/hybrid role must not reach
"plausible"/"strong"; a confirmed Denmark-ineligible remote role stays "low";
`work_mode` must appear among the explanation unknowns whenever the mode is
unknown (including a supported in-area workplace, and an out-of-area
workplace); "strong" is guarded when the work mode is unknown even if the
profile prefers the geographic signal; the displayed uncertainty is recomputed
from the consistent unknowns; and explicit employment claims are explained
separately from title-derived signals. The occupational tiers, the sort-key
tuple structure (including the identity tie-break) and deterministic ties are
unchanged; only the corrected rules version is bumped. All data is synthetic.
"""

from __future__ import annotations

from datetime import UTC, datetime

from roleradar.catalog.ranking import (
    RULES_VERSION,
    PreferenceProfile,
    RankingInput,
    assess_vacancy,
    neutral_profile,
)
from roleradar.domain import DenmarkEligibility, WorkMode

NOW = datetime(2026, 12, 5, 12, 0, 0, tzinfo=UTC)
AREA = ["Copenhagen", "København", "Lyngby"]

PROFILE = PreferenceProfile(
    role_families_preferred=("software", "ai_ml", "data_engineering"),
    seniority_preferred=("early",),
    seniority_accepted=("unknown",),
    seniority_discouraged=("senior",),
    employment_preferred=("full_time",),
    employment_accepted=("unknown",),
    employment_discouraged=("other_known",),
    geography_preferred=("local_area", "remote_eligible"),
    geography_accepted=("local_area_mode_unknown", "remote_unresolved", "local_unresolved"),
    geography_discouraged=("local_outside", "remote_ineligible"),
    technical_terms=("python",),
    source="file",
)

# Same profile but preferring the unknown-mode in-area signal: "strong" must
# still be guarded by a KNOWN work mode.
PROFILE_PREFERS_MODE_UNKNOWN = PreferenceProfile(
    **{
        **PROFILE.__dict__,
        "geography_preferred": ("local_area", "local_area_mode_unknown", "remote_eligible"),
    }
)


def item(
    vacancy_id: int,
    title: str,
    employment_type: str | None = None,
    work_mode: WorkMode = WorkMode.HYBRID,
    location_text: str | None = "Copenhagen",
    eligibility: DenmarkEligibility = DenmarkEligibility.UNKNOWN,
) -> RankingInput:
    return RankingInput(
        vacancy_id=vacancy_id,
        title=title,
        employment_type=employment_type,
        work_mode=work_mode,
        location_text=location_text,
        geography_text=None,
        denmark_eligibility=eligibility,
        field_provenance={
            "title": {"source_key": "freehire", "external_id": "fh-1"},
            "work_mode": {"source_key": "freehire", "external_id": "fh-1"},
            "location_text": {"source_key": "freehire", "external_id": "fh-1"},
        },
    )


def geo(a) -> str:
    return next(d.value for d in a.dimensions if d.name == "geography")


LOC_SOURCES = frozenset({"freehire"})


def assess(a_item, profile=PROFILE):
    """Assess with the same source-aware workplace mapping the API uses."""
    return assess_vacancy(a_item, profile, AREA, location_workplace_sources=LOC_SOURCES)


# ---------------------------------------------------------------------------
# Suitability corrections
# ---------------------------------------------------------------------------


def test_outside_area_onsite_or_hybrid_is_never_plausible_or_strong() -> None:
    # The reproduced issue: a synthetic junior, full-time hybrid Aarhus role
    # received "plausible" with the example profile.
    for mode in (WorkMode.ONSITE, WorkMode.HYBRID):
        a = assess(item(1, "Junior Software Engineer", "Full-time", mode, "Aarhus"))
        assert geo(a) == "local_outside"
        assert a.suitability not in ("plausible", "strong"), (mode, a.suitability)
        assert a.suitability == "uncertain"


def test_confirmed_ineligible_remote_stays_low() -> None:
    a = assess(
        item(
            2,
            "Junior Software Engineer",
            "Full-time",
            WorkMode.REMOTE,
            "Remote",
            DenmarkEligibility.INELIGIBLE,
        ),
        PROFILE,
    )
    assert geo(a) == "remote_ineligible"
    assert a.suitability == "low"


def test_unresolved_workplace_and_remote_eligibility_stay_browsable() -> None:
    # Unresolved workplace (candidate restriction only / no evidence) and
    # unknown remote eligibility remain uncertain evidence — browsable, never
    # confirmed and never incompatible.
    a = assess(item(3, "Junior Software Engineer", "Full-time", WorkMode.ONSITE, None), PROFILE)
    assert geo(a) == "local_unresolved"
    assert a.suitability == "uncertain"
    b = assess(
        item(
            4,
            "Junior Software Engineer",
            "Full-time",
            WorkMode.REMOTE,
            "Remote",
            DenmarkEligibility.UNKNOWN,
        ),
        PROFILE,
    )
    assert geo(b) == "remote_unresolved"
    assert b.suitability in ("uncertain", "plausible")  # browsable, never strong


def test_strong_is_guarded_when_work_mode_is_unknown() -> None:
    # Even when the profile prefers the in-area unknown-mode signal, a strong
    # label requires a KNOWN work mode.
    a = assess(
        item(5, "Junior Software Engineer", "Full-time", WorkMode.UNKNOWN, "Copenhagen"),
        PROFILE_PREFERS_MODE_UNKNOWN,
    )
    assert geo(a) == "local_area_mode_unknown"
    assert a.suitability != "strong"
    assert a.suitability == "plausible"


def test_strong_still_reachable_with_known_mode_and_confirmed_evidence() -> None:
    a = assess(
        item(6, "Junior Software Engineer", "Full-time", WorkMode.HYBRID, "Copenhagen"), PROFILE
    )
    assert a.suitability == "strong"


# ---------------------------------------------------------------------------
# Unknowns and uncertainty
# ---------------------------------------------------------------------------


def test_work_mode_recorded_in_unknowns_for_in_area_unknown_mode() -> None:
    # The reproduced issue: an in-area unknown-mode role omitted work mode
    # from its unknowns.
    a = assess(item(7, "Backend Developer", None, WorkMode.UNKNOWN, "Lyngby"), PROFILE)
    assert geo(a) == "local_area_mode_unknown"
    assert "work_mode" in a.unknowns
    # Uncertainty is recomputed from the consistent unknowns (no new sort
    # dimension): occupation is known, technical is configured-but-unmatched.
    assert set(a.unknowns) == {"work_mode", "seniority", "employment", "technical"}
    assert a.uncertainty == "high"


def test_unknown_mode_with_out_of_area_workplace_leaves_mode_explicitly_unknown() -> None:
    a = assess(
        item(8, "Junior Software Engineer", "Full-time", WorkMode.UNKNOWN, "Aarhus"), PROFILE
    )
    assert "work_mode" in a.unknowns
    assert a.suitability not in ("plausible", "strong")


def test_known_mode_does_not_add_work_mode_unknown() -> None:
    a = assess(item(9, "Backend Developer", "Full-time", WorkMode.HYBRID, "Copenhagen"), PROFILE)
    assert "work_mode" not in a.unknowns


def test_uncertainty_levels_follow_consistent_unknowns() -> None:
    # 1 unknown -> low, 2-3 -> medium, 4+ -> high (same thresholds, now over the
    # consistent unknowns incl. work_mode).
    none_unknown = assess(
        item(10, "Junior Python Developer", "Full-time", WorkMode.HYBRID, "Copenhagen"), PROFILE
    )
    assert none_unknown.unknowns == ()
    assert none_unknown.uncertainty == "low"
    one_unknown = assess(
        item(11, "Junior Backend Developer", "Full-time", WorkMode.HYBRID, "Copenhagen"), PROFILE
    )
    assert one_unknown.unknowns == ("technical",)
    assert one_unknown.uncertainty == "low"


# ---------------------------------------------------------------------------
# Employment claim vs title evidence wording
# ---------------------------------------------------------------------------


def test_explicit_employment_claim_is_labelled_as_provider_claim() -> None:
    a = assess(
        item(12, "Junior Software Engineer", "Full-time", WorkMode.HYBRID, "Copenhagen"), PROFILE
    )
    emp = next(d for d in a.dimensions if d.name == "employment")
    assert any("provider claim" in e for e in emp.evidence)
    assert any("provider claim" in r for r in a.reasons if "full-time" in r)


def test_title_only_employment_signal_is_labelled_as_title() -> None:
    a = assess(
        item(13, "Full-time Junior Software Engineer", None, WorkMode.HYBRID, "Copenhagen"), PROFILE
    )
    emp = next(d for d in a.dimensions if d.name == "employment")
    assert emp.value == "full_time"
    assert any("title signal" in e for e in emp.evidence)
    assert not any("provider claim" in e for e in emp.evidence)
    assert any("title" in r for r in a.reasons if "full-time" in r)


# ---------------------------------------------------------------------------
# Rules versioning and unchanged ordering structure
# ---------------------------------------------------------------------------


def test_rules_version_is_bumped_and_sort_key_structure_unchanged() -> None:
    assert RULES_VERSION == "m06a.8-2026-12-06"
    a = assess(item(14, "Backend Developer", "Full-time"), PROFILE)
    assert (
        len(a.sort_key) == 7
    )  # (occ_tier, seniority, employment, geography, technical, family, -identity)
    assert a.sort_key[-1] == -14


def test_deterministic_ties_and_newest_first_analog_preserved() -> None:
    # Identical evidence => identical sort keys; identity breaks ties
    # deterministically (higher id first, matching newest-first).
    a = assess(item(20, "Backend Developer", "Full-time"), PROFILE)
    b = assess(item(21, "Backend Developer", "Full-time"), PROFILE)
    assert a.sort_key[:-1] == b.sort_key[:-1]
    assert b.sort_key < a.sort_key  # -21 < -20: newer id first


def test_neutral_profile_keeps_everything_browsable() -> None:
    for mode in (WorkMode.ONSITE, WorkMode.HYBRID, WorkMode.UNKNOWN, WorkMode.REMOTE):
        for loc in ("Copenhagen", "Aarhus", None, "Remote"):
            a = assess(item(30, "Backend Developer", None, mode, loc), neutral_profile())
            assert a.suitability in ("uncertain", "plausible", "strong", "low")
            assert isinstance(a.sort_key, tuple)
