"""M05A regression tests — the shared conservative place matcher (slice 1).

Reproduces the reported false municipality matches against the REAL matcher
entry points before the fix: `Lyngbyvej 20, Aarhus` (a street name in another
locality) and `New Copenhagen, Alaska` (a different locality's name carrying
the Copenhagen token) were accepted as in-area by the old raw substring rule,
as were near/exclusion phrasing and broad regions. Accepted evidence must
survive: `Copenhagen, Denmark`, `København K`, `Kongens Lyngby, Denmark`,
case/Unicode normalization, configured multi-word and hyphenated names, Danish
district suffixes, and a genuine multi-location alternative
(`Copenhagen / Stockholm`, incl. an ATS alternate workplace).

All data is synthetic.
"""

from __future__ import annotations

import pytest

from roleradar.catalog.workplace import assess_workplace

AREA = ["Copenhagen", "København", "Frederiksberg", "Lyngby-Taarbæk", "Lyngby", "Høje-Taastrup"]
LOC_SOURCES = frozenset({"freehire", "lever-acme"})
GEO_SOURCES = frozenset({"lever-acme"})


def prov(field: str, source: str) -> dict[str, object]:
    return {field: {"source_key": source, "external_id": "x"}}


def assess(
    location: str | None,
    geography: str | None = None,
    *,
    loc_src: str = "freehire",
    geo_src: str | None = None,
):
    return assess_workplace(
        location,
        geography,
        AREA,
        provenance={
            **prov("location_text", loc_src),
            **({"geography_text": {"source_key": geo_src}} if geo_src else {}),
        },
        location_workplace_sources=LOC_SOURCES,
        geography_workplace_sources=GEO_SOURCES,
    )


# ---------------------------------------------------------------------------
# Accepted in-area evidence (must stay in_area after the fix)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "Copenhagen, Denmark",
        "Copenhagen",
        "copenhagen",
        "København K",  # Danish district suffix preserved
        "København Ø",
        "KONGENS LYNGBY, Denmark",  # case + multi-word locality
        "København",
        "Lyngby-Taarbæk",  # configured hyphenated name
        "Lyngby Taarbæk",  # space variant of the hyphenated name
        "Høje-Taastrup",
        "Høje Taastrup",
        "Frederiksberg C",
        "Copenhagen / Stockholm",  # genuine multi-location alternative
        "København eller Stockholm",  # Danish alternative separator
        "Copenhagen, Denmark (hybrid)",
    ],
)
def test_accepted_in_area_evidence(text: str) -> None:
    result = assess(text)
    assert result.verdict == "in_area", result.evidence
    assert result.municipality is not None
    assert result.field == "location_text"
    assert result.source_key == "freehire"


def test_alternate_ats_workplace_counts() -> None:
    # geography_text is an established ALTERNATE workplace for ATS kinds only.
    result = assess(None, "Aarhus, Copenhagen, Lyngby", geo_src="lever-acme")
    assert result.verdict == "in_area"
    assert result.field == "geography_text"
    assert result.source_key == "lever-acme"


def test_danish_o_district_suffix_in_alternative_workplace() -> None:
    # Codex review: the Lever adapter comma-joins allLocations + country into
    # geography_text, so a supported workplace field can contain a foreign
    # alternative plus `København Ø`. The folded `ø` is a district suffix like
    # `K`, so the Danish alternative must still qualify the whole place name.
    result = assess(None, "Stockholm, København Ø, SE", geo_src="lever-acme")
    assert result.verdict == "in_area", result.evidence
    assert result.municipality == "København"
    assert result.field == "geography_text"
    assert result.source_key == "lever-acme"
    # The ASCII spelling of the same suffix keeps working too.
    assert assess(None, "Stockholm, København O, SE", geo_src="lever-acme").verdict == "in_area"


def test_primary_location_wins_over_non_workplace_geography() -> None:
    # freehire geography_text is broad search-region data, not a workplace.
    result = assess("Lyngby", "Worldwide", geo_src="freehire")
    assert result.verdict == "in_area"
    assert result.municipality == "Lyngby"


# ---------------------------------------------------------------------------
# Rejected false in-area evidence (the reproduced issues)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Lyngbyvej 20, Aarhus", "outside_area"),  # street name in another locality
        ("New Copenhagen, Alaska", "outside_area"),  # contradictory locality
        ("Lyngby-vej 20, Aarhus", "outside_area"),  # hyphenated street name
        ("near Copenhagen", "unresolved"),  # near phrasing cannot qualify
        ("omkring København", "unresolved"),
        ("Copenhagen area", "unresolved"),  # broad qualifier: ambiguous
        ("Greater Copenhagen", "unresolved"),
        ("Hovedstaden", "unresolved"),  # broad region
        ("Europe", "unresolved"),  # broad region
        ("Remote", "unresolved"),  # bare remote wording
        ("Worldwide", "unresolved"),
        ("Stockholm, Göteborg", "outside_area"),  # exclusively foreign
        ("Berlin, Germany", "outside_area"),
    ],
)
def test_false_or_ambiguous_evidence_is_not_in_area(text: str, expected: str) -> None:
    result = assess(text)
    assert result.verdict == expected, f"{text!r}: {result.evidence}"
    if expected == "outside_area":
        assert result.municipality is None


@pytest.mark.parametrize(
    "text",
    [
        "near Copenhagen, Denmark",  # qualified city + country suffix
        "Greater Copenhagen, Denmark",  # broad-qualified city + country suffix
        "Copenhagen area, Denmark",
        "Denmark",  # country-only text names no locality
        "Remote, Denmark",  # bare remote wording + country supplies no workplace
    ],
)
def test_country_qualified_ambiguous_locations_stay_unresolved(text: str) -> None:
    # Codex review: a country suffix does not establish that an unspecified
    # workplace is outside the configured municipalities — the remaining
    # address hierarchy supplies only a country, so the verdict stays
    # unresolved (unknown beats unsupported, AGENTS.md data invariants).
    result = assess(text)
    assert result.verdict == "unresolved", f"{text!r}: {result.evidence}"


def test_candidate_restriction_only_stays_unresolved() -> None:
    # A candidate restriction naming Copenhagen is not a workplace: the
    # contributing source's geography mapping is not a workplace mapping.
    result = assess(None, "Copenhagen, Denmark", geo_src="remotive")
    assert result.verdict == "unresolved"


def test_no_provenance_geography_never_counts() -> None:
    result = assess_workplace(
        None,
        "Copenhagen, Denmark",
        AREA,
        provenance=None,
        location_workplace_sources=LOC_SOURCES,
        geography_workplace_sources=GEO_SOURCES,
    )
    assert result.verdict == "unresolved"


def test_no_evidence_at_all_is_unresolved() -> None:
    assert assess(None).verdict == "unresolved"


def test_municipality_recorded_in_evidence() -> None:
    result = assess("København K")
    assert result.municipality == "København"
    assert "København" in result.evidence and "location_text" in result.evidence
