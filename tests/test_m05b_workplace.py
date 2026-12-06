"""M05B regression tests — the two narrowly scoped M05A workplace-matcher
follow-ups.

1. A whole municipality-name match must not bypass contradictory country
   evidence: "Copenhagen, Sweden" is a Copenhagen in Sweden, not the
   configured Danish Copenhagen, so it is outside_area. Legitimate configured
   FOREIGN municipalities ("Berlin, Germany" under ``area=["Berlin"]``) and
   genuine ATS alternate workplaces ("Stockholm, København Ø, SE") still
   qualify.
2. Newline-separated workplace alternatives keep their delimiter: whitespace
   normalization used to collapse the newline before the alternative split,
   so "Copenhagen\\nStockholm" was assessed as one run-together phrase instead
   of two alternatives. The documented newline-alternative behavior is now
   regression-tested.

All data is synthetic.
"""

from __future__ import annotations

import pytest

from roleradar.catalog.workplace import assess_workplace, place_verdict

AREA = ["Copenhagen", "København", "Frederiksberg", "Lyngby-Taarbæk", "Lyngby", "Høje-Taastrup"]
LOC_SOURCES = frozenset({"freehire", "lever-acme"})
GEO_SOURCES = frozenset({"lever-acme"})


def prov(field: str, source: str) -> dict[str, object]:
    return {field: {"source_key": source, "external_id": "x"}}


def assess(location: str | None, geography: str | None = None, *, geo_src: str | None = None):
    return assess_workplace(
        location,
        geography,
        AREA,
        provenance={
            **prov("location_text", "freehire"),
            **({"geography_text": {"source_key": geo_src}} if geo_src else {}),
        },
        location_workplace_sources=LOC_SOURCES,
        geography_workplace_sources=GEO_SOURCES,
    )


# ---------------------------------------------------------------------------
# Follow-up 1: whole municipality match vs contradictory country evidence
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "Copenhagen, Sweden",
        "København, Sverige",
        "Copenhagen, Norway",
        "Lyngby, Germany",
        "Copenhagen, Sweden (onsite)",
    ],
)
def test_whole_municipality_match_does_not_bypass_contradictory_country(text: str) -> None:
    # Reproduced before the fix: these returned in_area through the whole
    # place-name carve-out. The later comma segment places the municipality
    # in a non-Denmark country, so the evidence is contradictory.
    result = place_verdict(text, AREA)
    assert result.verdict == "outside_area", f"{text!r}: {result.detail}"
    assert result.municipality is None
    # Same through the shared workplace assessment (source-traced field).
    result = assess(text)
    assert result.verdict == "outside_area", result.evidence
    assert result.field == "location_text" and result.source_key == "freehire"


@pytest.mark.parametrize(
    ("text", "area"),
    [
        ("Berlin, Germany", ["Berlin"]),  # configured foreign municipality
        ("Stockholm, København Ø, SE", AREA),  # genuine ATS alternate workplace
        ("Stockholm, København O, SE", AREA),
        ("Copenhagen / Stockholm", AREA),  # genuine multi-location alternative
        ("Copenhagen, London, Berlin", AREA),  # comma-separated city alternatives
    ],
)
def test_legitimate_foreign_and_alternate_evidence_still_qualifies(text: str, area) -> None:
    assert place_verdict(text, area).verdict == "in_area", text


@pytest.mark.parametrize(
    "text",
    [
        "Copenhagen, Alaska",  # a US state qualifies the place name (region)
        "Copenhagen, UK",  # country code qualifies the place name
        "Copenhagen, Nørrebro, Sweden",  # district text keeps the scan running
    ],
)
def test_later_country_or_region_segment_taints_whole_match(text: str) -> None:
    assert place_verdict(text, AREA).verdict == "outside_area", text


@pytest.mark.parametrize(
    "text",
    [
        # Codex review: a country suffix closes the preceding place, so a
        # later foreign country belongs to the later alternative city.
        "Copenhagen, Denmark, Stockholm, Sweden",
        # Another specific foreign place is a new alternative boundary.
        "Copenhagen, Stockholm, Sweden",
        "Copenhagen, London, Berlin",
    ],
)
def test_later_country_does_not_taint_across_a_place_boundary(text: str) -> None:
    assert place_verdict(text, AREA).verdict == "in_area", text


def test_configured_foreign_municipality_via_assessment() -> None:
    result = assess_workplace(
        "Berlin, Germany",
        None,
        ["Berlin"],
        provenance=prov("location_text", "freehire"),
        location_workplace_sources=LOC_SOURCES,
    )
    assert result.verdict == "in_area"
    assert result.municipality == "Berlin"


def test_denmark_suffix_still_qualifies() -> None:
    # "Copenhagen, Denmark" is consistent, not contradictory.
    assert place_verdict("Copenhagen, Denmark", AREA).verdict == "in_area"
    assert assess("Copenhagen, Denmark").verdict == "in_area"


# ---------------------------------------------------------------------------
# Follow-up 2: newline-separated alternatives keep their delimiter
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "Copenhagen\nStockholm",
        "Stockholm\nCopenhagen",
        "Copenhagen\n\nStockholm",  # repeated newlines
        "Copenhagen \n Stockholm",  # surrounding whitespace
        "Copenhagen\nLyngbyvej 20, Aarhus",  # first alternative qualifies
        "Lyngbyvej 20, Aarhus\nCopenhagen",  # second alternative qualifies
    ],
)
def test_newline_separated_alternatives_are_split_before_folding(text: str) -> None:
    # Reproduced before the fix: the newline was collapsed to a space before
    # the alternative split, so "Copenhagen\nStockholm" was one component and
    # came out outside_area (the Stockholm token tainted the partial match).
    result = place_verdict(text, AREA)
    assert result.verdict == "in_area", f"{text!r}: {result.detail}"
    assert result.municipality in ("Copenhagen", "København")


def test_newline_separated_foreign_only_stays_outside() -> None:
    assert place_verdict("Berlin\nStockholm", AREA).verdict == "outside_area"
    assert place_verdict("Berlin\nLyngbyvej 20, Aarhus", AREA).verdict == "outside_area"


def test_newline_alternatives_through_assessment() -> None:
    result = assess("Copenhagen\nStockholm")
    assert result.verdict == "in_area", result.evidence
    assert result.field == "location_text"
    assert result.source_key == "freehire"
