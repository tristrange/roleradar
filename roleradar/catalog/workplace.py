"""Shared workplace assessment (M06A.1) — one workplace verdict used by the
local feed, the relevance geography dimension and the discovery summary, so
all three always agree at one clock.

Field semantics are traced to the CONTRIBUTING occurrence (its source key via
the projection's per-field provenance), not guessed from the raw text:

- ``location_text`` is a supported workplace field only for provider kinds
  whose adapter mapping documents it as the provider-reported workplace
  location (``WORKPLACE_LOCATION_KINDS``). Jobicy, for example, maps its
  ``jobGeo`` candidate-geo field there — that is a candidate requirement, not
  a workplace.
- ``geography_text`` is a mixed field: several providers (Himalayas, WWR,
  Jobicy, Remote OK, Remotive) use it for candidate location restrictions or
  broad search regions, which supply NO local workplace. It counts as an
  ALTERNATE workplace only where the existing mapping establishes that
  meaning — a known ATS secondary location (Lever ``categories.allLocations``
  + country, Ashby ``secondaryLocations`` / postal address) — i.e. kinds in
  ``WORKPLACE_GEOGRAPHY_KINDS``. Without provenance (a bare field value with
  no contributing source) geography_text is unclear and never counts.
- Bare ``Remote`` / ``Worldwide`` / ``Anywhere`` / broad region wording is not
  a workplace: such texts leave the workplace unresolved rather than
  "outside area".

Workplace geography, work mode and remote (Denmark) eligibility stay separate
facts: a Danish workplace is never read as remote eligibility, and remote
eligibility is classified only from explicit restriction evidence
(``roleradar.catalog.geo.classify_eligibility``).
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from roleradar.config import SourceConfig

__all__ = [
    "WORKPLACE_GEOGRAPHY_KINDS",
    "WORKPLACE_LOCATION_KINDS",
    "WorkplaceAssessment",
    "assess_workplace",
    "workplace_sources_from_config",
]

# Provider adapter kinds whose `location_text` mapping is a provider-reported
# workplace location (Lever categories.location, Ashby job.location,
# Freehire row.location, Arbeitnow row.location, Jobdanmark address,
# Careers Denmark location).
WORKPLACE_LOCATION_KINDS = frozenset(
    {"lever", "ashby", "freehire", "arbeitnow", "jobdanmark", "careersdenmark"}
)
# Provider adapter kinds whose `geography_text` mapping is an ESTABLISHED
# alternate workplace (a known ATS secondary location), not a candidate
# restriction or broad search region.
WORKPLACE_GEOGRAPHY_KINDS = frozenset({"lever", "ashby"})

# Wording that names no workplace at all (bare remote / broad region tokens).
_NON_WORKPLACE_TOKEN = re.compile(
    r"\b(?:remote|worldwide|anywhere|global|work\s+from\s+home|wfh|europe|emea|eea|eu)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class WorkplaceAssessment:
    """One workplace verdict traced to its contributing field and source.

    `verdict` is "in_area" (a supported workplace matches a configured area
    entry), "outside_area" (supported workplace evidence exists but matches
    no configured area entry) or "unresolved" (no supported workplace
    evidence). `evidence` is the human-readable explanation naming the
    matched workplace field and its source.
    """

    verdict: str
    municipality: str | None = None
    field: str | None = None
    source_key: str | None = None
    evidence: str = ""


def _is_workplace_text(text: str) -> bool:
    """True when the text carries more than bare remote/broad-region wording."""
    return bool(_NON_WORKPLACE_TOKEN.sub(" ", text).strip(" ,;:-()[]"))


def _source_of(provenance: dict[str, object] | None, field: str) -> str | None:
    prov = provenance.get(field) if provenance else None
    if isinstance(prov, dict):
        source = prov.get("source_key")
        if isinstance(source, str) and source:
            return source
    return None


def assess_workplace(
    location_text: str | None,
    geography_text: str | None,
    municipalities: Sequence[str],
    *,
    provenance: dict[str, object] | None = None,
    location_workplace_sources: frozenset[str] | set[str] = frozenset(),
    geography_workplace_sources: frozenset[str] | set[str] = frozenset(),
) -> WorkplaceAssessment:
    """Assess the workplace from supported fields traced to their sources.

    `location_workplace_sources` / `geography_workplace_sources` are the
    source keys whose respective field mapping is a supported (alternate)
    workplace; a field whose contributing source is not in its set (or whose
    meaning is otherwise unclear) is not workplace evidence. A `location_text`
    with NO provenance source at all still counts (direct/unit use), while a
    `geography_text` without provenance never does (mixed-field meaning).
    """
    candidates: list[tuple[str, str, str | None]] = []
    excluded: list[str] = []
    loc_src = _source_of(provenance, "location_text")
    geo_src = _source_of(provenance, "geography_text")
    if location_text and location_text.strip():
        if loc_src is None or loc_src in location_workplace_sources:
            candidates.append(("location_text", location_text, loc_src))
        else:
            excluded.append(f"location_text (source {loc_src}: not a workplace mapping)")
    if geography_text and geography_text.strip():
        if geo_src is not None and geo_src in geography_workplace_sources:
            candidates.append(("geography_text", geography_text, geo_src))
        else:
            excluded.append(
                "geography_text (source "
                + (geo_src or "unknown")
                + ": candidate restriction / broad region, not a workplace)"
            )
    workplace_texts = [(f, t, s) for f, t, s in candidates if _is_workplace_text(t)]
    non_workplace_only = [f for f, t, _ in candidates if not _is_workplace_text(t)]
    if not workplace_texts:
        if candidates and non_workplace_only:
            detail = (
                "only bare remote/broad-region wording ("
                + ", ".join(sorted(set(non_workplace_only)))
                + ") supplies no local workplace"
            )
        elif excluded:
            detail = "no supported workplace field: " + "; ".join(excluded)
        else:
            detail = "no workplace evidence at all"
        return WorkplaceAssessment("unresolved", evidence=f"workplace unresolved — {detail}")
    lowered = [(f, t.lower(), s) for f, t, s in workplace_texts]
    for m in municipalities:
        for field, text, src in lowered:
            if m.lower() in text:
                src_note = f", source {src}" if src else ""
                matched_text = next(t for f, t, s in workplace_texts if f == field and s == src)
                return WorkplaceAssessment(
                    "in_area",
                    municipality=m,
                    field=field,
                    source_key=src,
                    evidence=(
                        f'workplace match "{m}" in field {field}{src_note} (text "{matched_text}")'
                    ),
                )
    fields = ", ".join(sorted({f for f, _, _ in workplace_texts}))
    srcs = ", ".join(sorted({s for _, _, s in workplace_texts if s}))
    return WorkplaceAssessment(
        "outside_area",
        field=workplace_texts[0][0],
        source_key=workplace_texts[0][2],
        evidence=(
            f"supported workplace evidence present (field(s) {fields}"
            + (f", source(s) {srcs}" if srcs else "")
            + ") but no configured area entry matches"
        ),
    )


def workplace_sources_from_config(
    sources: Mapping[str, SourceConfig],
) -> tuple[frozenset[str], frozenset[str]]:
    """(location_workplace_sources, geography_workplace_sources) for the
    configured sources, by provider adapter kind."""
    loc: set[str] = set()
    geo: set[str] = set()
    for key, cfg in sources.items():
        kind = cfg.provider_kind
        if kind in WORKPLACE_LOCATION_KINDS:
            loc.add(key)
        if kind in WORKPLACE_GEOGRAPHY_KINDS:
            geo.add(key)
    return frozenset(loc), frozenset(geo)
