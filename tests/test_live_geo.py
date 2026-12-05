"""Unit tests for the M04F live workplace-evidence geo classifier (no network).

Regression focus (post-merge review of M04F):

- the word-boundary assertions of `_NON_DENMARK_RE` apply to the WHOLE grouped
  set of alternatives, so short geographic tokens ("uk", "usa", "oslo",
  "polen", ...) never match inside unrelated words ("Duke", "Medusa",
  "PolenStreet", ...);
- multiple valid workplace locations are alternatives: an explicit foreign
  alternative never excludes a vacancy that also has verified Copenhagen /
  Danish workplace evidence, while exclusively foreign locations do exclude;
- unknown remote eligibility is preserved: a Danish workplace or a regional
  search never turns into Denmark eligibility evidence.
"""

from __future__ import annotations

import pytest

from roleradar.live.geo import (
    area_match,
    danish_evidence,
    explicit_geo_mismatch,
    workplace_excludes_denmark,
)

AREA = ["Copenhagen", "København", "Frederiksberg", "Lyngby"]


# ---------------------------------------------------------------------------
# Word boundaries: short tokens inside unrelated words are NOT mismatches
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "Duke University (US campus)",  # "uk" inside "Duke"
        "Medusa Hotels",  # "usa" inside "Medusa"
        "Souk & Spa, Marrakech",  # "uk" inside "Souk"
        "PolenStreet Bar",  # "polen" inside a compound word
        "Osloer Tea Room",  # "oslo" inside a longer word
        "Berliner Bakery",  # "berlin" inside a longer word
        "Copenhagen South Harbour",  # Danish compound, no foreign token
        "Remote, EU",  # regional hit: not a mismatch
        "Worldwide",  # bare remote: not a mismatch
        "Flexible workplace",  # unrecognized: not a mismatch
        "",  # empty
    ],
)
def test_short_tokens_inside_unrelated_words_are_not_mismatches(text: str) -> None:
    assert explicit_geo_mismatch(text) is False


@pytest.mark.parametrize(
    "text",
    [
        "Stockholm",
        "Malmö, Sverige",
        "Berlin, Germany",
        "London office",
        "The UK office only",
        "USA",
        "New York, USA",
        "copenhagen is NOT the workplace; berlin only",  # explicit foreign
        "Göteborg eller Oslo",
    ],
)
def test_explicit_foreign_geography_is_a_mismatch(text: str) -> None:
    assert explicit_geo_mismatch(text) is True


def test_danish_evidence_tokens() -> None:
    assert danish_evidence("Copenhagen") is True
    assert danish_evidence("København, Danmark") is True
    assert danish_evidence("Denmark-based, hybrid") is True
    assert danish_evidence("Aarhus") is False  # Danish city, but not a DK token
    assert danish_evidence("Stockholm") is False
    assert danish_evidence(None) is False
    assert danish_evidence("") is False


def test_area_match_uses_the_shared_component_matcher_not_substrings() -> None:
    # M05A: area_match delegates to the shared conservative place matcher in
    # roleradar.catalog.workplace — case/Unicode-insensitive whole place
    # components, never raw substrings.
    assert area_match("Copenhagen South", None, AREA) is True
    assert area_match(None, "lyngby campus", AREA) is True
    assert area_match("KØBENHAVN K", None, AREA) is True  # case + Unicode + district suffix
    assert area_match("Copenhagen / Stockholm", None, AREA) is True  # multi-location alternative
    assert area_match("Aarhus", None, AREA) is False
    assert area_match(None, None, AREA) is False
    # The reproduced false matches stay out of the area.
    assert (
        area_match("Lyngbyvej 20, Aarhus", None, AREA) is False
    )  # street name in another locality
    assert area_match("New Copenhagen, Alaska", None, AREA) is False  # contradictory locality
    assert area_match("near Copenhagen", None, AREA) is False  # near phrasing
    assert area_match("Hovedstaden", None, AREA) is False  # broad region


# ---------------------------------------------------------------------------
# Multi-location semantics: alternatives vs genuinely foreign-only evidence
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("location", "geography", "excluded"),
    [
        # Multiple valid workplace locations incl. a verified Danish one:
        ("Copenhagen / Stockholm", None, False),
        ("Copenhagen, London, Berlin", None, False),
        ("København eller Stockholm", None, False),
        ("Stockholm (alternative: Lyngby)", None, False),
        ("Berlin — also possible in Frederiksberg", None, False),
        (None, "Copenhagen, Denmark (or Stockholm)", False),
        # Genuinely foreign-only evidence:
        ("Stockholm, Göteborg, Malmö", None, True),
        ("Malmö, Sverige", None, True),
        ("Berlin, Germany", None, True),
        ("London, UK", None, True),
        # Other Danish workplaces: kept, but NOT Denmark-eligibility evidence:
        ("Aarhus, Danmark", None, False),
        ("Odense", None, False),
        # Unresolved remote geography: kept, eligibility stays unknown:
        ("Remote", None, False),
        ("Remote, worldwide", None, False),
        ("Europe", None, False),
        (None, None, False),
    ],
)
def test_workplace_excludes_denmark_multi_location_semantics(
    location: str | None, geography: str | None, excluded: bool
) -> None:
    assert workplace_excludes_denmark(location, geography, AREA) is excluded


def test_danish_workplace_does_not_create_eligibility_evidence() -> None:
    # A Danish workplace is workplace evidence only: the geo classifier never
    # returns an eligibility verdict, and danish_evidence("Aarhus") is False —
    # "Aarhus" alone is not a Denmark token (eligibility stays unknown unless
    # the text explicitly names Denmark/Copenhagen or matches the area list).
    assert danish_evidence("Aarhus") is False
    assert workplace_excludes_denmark("Aarhus", None, AREA) is False
    assert area_match("Aarhus", None, AREA) is False
