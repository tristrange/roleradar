"""Workplace-evidence classification for the M04F live search (read-side only).

Pure functions over provider-stated workplace text — never persisted, never
part of identity:

- `area_match` applies the editable municipality list to the raw workplace
  evidence (same case-insensitive substring rule as the catalog local view).
- `explicit_geo_mismatch` detects an EXPLICIT non-Denmark geography statement
  (word-bounded country/city names outside Denmark). A regional hit, a Danish
  address or a bare `Remote`/`Worldwide` is NOT a mismatch — it leaves remote
  eligibility unknown and the row stays displayed and labelled unresolved.
  Unrecognized text is never silently treated as a mismatch (unknown beats
  unsupported — same conservative rule as the catalog geo classifier in
  `roleradar/catalog/geo.py`; the two modules stay separate, but share the
  word-boundary semantics — coordinate any shared token list with M06A).
- `workplace_excludes_denmark` combines the two: a vacancy is excluded only
  when the workplace evidence names an explicit non-Denmark geography AND
  carries NO verified Danish evidence (Copenhagen-area municipality match or
  an explicit Denmark/Copenhagen token). Multiple valid workplace locations
  are alternatives (OR): "Copenhagen / Stockholm" keeps the row, while
  exclusively foreign locations ("Stockholm, Göteborg") exclude it. A Danish
  workplace is never read as remote/Denmark ELIGIBILITY — eligibility stays a
  separate unknown fact.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

__all__ = [
    "area_match",
    "danish_evidence",
    "explicit_geo_mismatch",
    "workplace_excludes_denmark",
]


def area_match(
    location_text: str | None, geography_text: str | None, municipalities: Sequence[str]
) -> bool:
    """Case-insensitive substring match of raw workplace evidence against any
    configured area entry (Python form of the SQL area_match)."""
    haystacks = [location_text or "", geography_text or ""]
    lowered = [h.lower() for h in haystacks]
    return any(m.lower() in h for m in municipalities for h in lowered)


# Explicit non-Denmark geography tokens (English + Danish names and major
# cities outside Denmark), matched on word boundaries so e.g. "Polen" inside
# a longer Danish word never matches. Deliberately conservative: anything not
# listed here is unresolved, not a mismatch.
_NON_DENMARK_TOKENS = (
    "sweden",
    "sverige",
    "norway",
    "norge",
    "finland",
    "germany",
    "tyskland",
    "poland",
    "polen",
    "france",
    "frankrig",
    "spain",
    "spanien",
    "italy",
    "italien",
    "netherlands",
    "holland",
    "belgium",
    "belgien",
    "austria",
    "østrig",
    "switzerland",
    "schweiz",
    "united kingdom",
    "great britain",
    "england",
    "scotland",
    "wales",
    "ireland",
    "estonia",
    "estland",
    "latvia",
    "lettland",
    "lithuania",
    "litauen",
    "czech republic",
    "tjekkiet",
    "hungary",
    "ungarn",
    "romania",
    "rumænien",
    "bulgaria",
    "bulgarien",
    "greece",
    "grækenland",
    "portugal",
    "croatia",
    "kroatien",
    "serbia",
    "ukraine",
    "usa",
    "u.s.",
    "united states",
    "canada",
    "australia",
    "new zealand",
    "india",
    "china",
    "japan",
    "singapore",
    "uk",
    "stockholm",
    "oslo",
    "helsinki",
    "berlin",
    "hamburg",
    "münchen",
    "warsaw",
    "warszawa",
    "krakow",
    "prague",
    "praha",
    "vienna",
    "wien",
    "amsterdam",
    "rotterdam",
    "brussels",
    "bruxelles",
    "zurich",
    "zürich",
    "geneva",
    "london",
    "paris",
    "madrid",
    "barcelona",
    "milan",
    "rome",
    "dublin",
    "lisbon",
    "athens",
    "athen",
    "zagreb",
    "belgrade",
    "bucharest",
    "sofia",
    "toronto",
    "vancouver",
    "new york",
    "san francisco",
    "boston",
    "seattle",
    "austin",
)

# The lookarounds wrap the WHOLE grouped alternation: without the non-capturing
# group around the joined tokens, `(?<!...)` would bind only to the first
# alternative and `(?!...)` only to the last, so short tokens ("uk", "usa",
# "oslo", ...) would match inside unrelated words ("Duke", "Medusa", ...).
_NON_DENMARK_RE = re.compile(
    r"(?<![\wä])(?:" + "|".join(re.escape(t) for t in _NON_DENMARK_TOKENS) + r")(?![\wä])",
    re.IGNORECASE | re.UNICODE,
)

# Explicit Denmark evidence tokens.
_DENMARK_TOKENS = ("denmark", "danmark", "danish", "copenhagen", "københavn")
_DENMARK_RE = re.compile(
    r"(?<![\wä])(?:" + "|".join(re.escape(t) for t in _DENMARK_TOKENS) + r")(?![\wä])",
    re.IGNORECASE | re.UNICODE,
)


def explicit_geo_mismatch(text: str | None) -> bool:
    """True only when the workplace text explicitly names a non-Denmark
    geography. `Remote`/`Worldwide`/`Europe` and unrecognized text are not
    mismatches (eligibility stays unknown)."""
    if not text:
        return False
    return _NON_DENMARK_RE.search(text) is not None


def danish_evidence(text: str | None) -> bool:
    """True when the workplace text explicitly names Denmark/Copenhagen."""
    if not text:
        return False
    return _DENMARK_RE.search(text) is not None


def workplace_excludes_denmark(
    location_text: str | None,
    geography_text: str | None,
    municipalities: Sequence[str],
) -> bool:
    """True only when the workplace evidence is an EXPLICIT non-Denmark
    geography WITHOUT any verified Danish workplace alternative.

    Multiple valid workplace locations are alternatives (OR): a row that
    also has a Copenhagen-area municipality match or an explicit
    Denmark/Copenhagen token (e.g. "Copenhagen / Stockholm") is NOT excluded
    — the vacancy can be performed at the Danish workplace. Genuinely
    foreign-only evidence ("Stockholm, Göteborg, Malmö") IS excluded. A bare
    `Remote`/`Worldwide` or unrecognized text is never excluded, and a Danish
    workplace never implies remote or Denmark ELIGIBILITY (that stays a
    separate unknown fact).
    """
    texts = [t for t in (location_text, geography_text) if t]
    if not any(explicit_geo_mismatch(t) for t in texts):
        return False
    if any(danish_evidence(t) for t in texts):
        return False
    return not area_match(location_text, geography_text, municipalities)
