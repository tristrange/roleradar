"""Workplace-evidence classification for the M04F live search (read-side only).

Pure functions over provider-stated workplace text — never persisted, never
part of identity. M05A: the area match and the explicit non-Denmark geography
detection REUSE the shared conservative place matcher in
``roleradar.catalog.workplace`` (same token list, same word-boundary and
component semantics as the catalog local view), so the live display and the
retained catalog always agree on what counts as an in-area workplace.

- `area_match` applies the editable municipality list to the workplace
  evidence through the shared component matcher (no raw substring guessing:
  "Lyngbyvej 20, Aarhus" or "New Copenhagen, Alaska" are NOT in area).
- `explicit_geo_mismatch` detects an EXPLICIT non-Denmark geography statement
  (word-bounded country/city/state names outside Denmark). A regional hit, a
  Danish address or a bare `Remote`/`Worldwide` is NOT a mismatch — it leaves
  remote eligibility unknown and the row stays displayed and labelled
  unresolved. Unrecognized text is never silently treated as a mismatch
  (unknown beats unsupported — same conservative rule as the catalog geo
  classifier in `roleradar/catalog/geo.py`).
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

from roleradar.catalog.workplace import (
    explicit_non_denmark_geography,
    place_verdict,
)

__all__ = [
    "area_match",
    "danish_evidence",
    "explicit_geo_mismatch",
    "workplace_excludes_denmark",
]


def area_match(
    location_text: str | None, geography_text: str | None, municipalities: Sequence[str]
) -> bool:
    """Shared conservative in-area match over the workplace evidence (M05A):
    true only when a supported place component matches a configured area entry
    or an explicitly supported spelling — never a raw substring."""
    for text in (location_text, geography_text):
        if text and place_verdict(text, municipalities).verdict == "in_area":
            return True
    return False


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
    return explicit_non_denmark_geography(text)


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
