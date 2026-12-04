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
  unsupported — same conservative rule as the catalog geo classifier).
"""

from __future__ import annotations

import re
from collections.abc import Sequence

__all__ = ["area_match", "danish_evidence", "explicit_geo_mismatch"]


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
    "berlin",
)

_NON_DENMARK_RE = re.compile(
    r"(?<![\wä])" + "|".join(re.escape(t) for t in _NON_DENMARK_TOKENS) + r"(?![\wä])",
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
