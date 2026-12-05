"""Transient live-result ranking mapping (M06A.1, slice 3).

Thin mapping from the EXISTING transient live rows (mode-C board lookup and
Careers Denmark search, ADR 0007) onto the shared pure assessment in
``roleradar.catalog.ranking``. It ranks only metadata already permitted for
private in-session display — no added retrieval, retention or permission —
and keeps everything in memory: no persistent scores, catalog entries, match
edges, canonical live IDs or saved provider references.

- Substantive rank is DECOUPLED from caller-owned identity: each accepted row
  gets an in-memory ordinal from the normalized response order (across
  accepted MCP pages) before any sorting/filtering, passed as
  ``identity=-ordinal`` so the deterministic final tie-break keeps the
  returned order (the live analog of newest-first) and serves as the row key
  for that result set. No fabricated canonical vacancy IDs.
- Source-specific evidence is preserved: the provenance names the provider
  field behind each claim (Lever: ``text``, ``categories.location``,
  ``categories.allLocations``, ``workplaceType``, ``categories.commitment``;
  Careers Denmark: ``title``, ``location``, upstream ``source`` credit).
  Country, workplace and regional filter evidence leave remote (Denmark)
  eligibility UNKNOWN — only separately supported restriction evidence could
  claim it, and live results carry none.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from roleradar.catalog.ranking import (
    PreferenceProfile,
    RankingInput,
    RelevanceAssessment,
    assess_vacancy,
)
from roleradar.catalog.workplace import WORKPLACE_GEOGRAPHY_KINDS, WORKPLACE_LOCATION_KINDS
from roleradar.domain import DenmarkEligibility

if TYPE_CHECKING:
    from roleradar.live.service import LiveItem, LiveSearchItem

__all__ = ["AssessedLiveRow", "assess_live_rows"]

# The transient live row shapes (LiveItem / LiveSearchItem from live.service).
LiveRows = Sequence["LiveItem | LiveSearchItem"]

# Provider field labels behind each claim, per adapter kind — the explanation
# shows which provider field (or literal title signal) supported each claim.
_PROVIDER_FIELDS: dict[str, dict[str, str]] = {
    "lever": {
        "title": "text",
        "location_text": "categories.location",
        "geography_text": "categories.allLocations",
        "work_mode": "workplaceType",
        "employment_type": "categories.commitment",
    },
    "careersdenmark": {
        "title": "title",
        "location_text": "location",
        "geography_text": "location",
    },
}
_DEFAULT_FIELDS = {"title": "title", "location_text": "location", "geography_text": "geography"}


@dataclass(frozen=True)
class AssessedLiveRow:
    """One live row with its session-local ordinal and read-time assessment."""

    ordinal: int
    assessment: RelevanceAssessment


def assess_live_rows(
    rows: LiveRows,
    *,
    source_key: str,
    provider_kind: str,
    profile: PreferenceProfile,
    area_municipalities: Sequence[str],
) -> list[AssessedLiveRow]:
    """Assess accepted live rows at the API presentation boundary (after
    provider validation and filtering), assigning each an in-memory ordinal
    from the normalized response order. Pure and transient: nothing is
    persisted and no provider is contacted."""
    fields = _PROVIDER_FIELDS.get(provider_kind, _DEFAULT_FIELDS)
    location_sources = (
        frozenset({source_key}) if provider_kind in WORKPLACE_LOCATION_KINDS else frozenset()
    )
    geography_sources = (
        frozenset({source_key}) if provider_kind in WORKPLACE_GEOGRAPHY_KINDS else frozenset()
    )
    # Careers Denmark maps the same workplace string into both raw fields.
    if provider_kind == "careersdenmark":
        geography_sources = frozenset({source_key})
    out: list[AssessedLiveRow] = []
    for ordinal, row in enumerate(rows):
        provenance: dict[str, object] = {}
        for field in ("title", "location_text", "geography_text", "work_mode", "employment_type"):
            if fields.get(field):
                provenance[field] = {"source_key": source_key, "field": fields[field]}
        item = RankingInput(
            vacancy_id=0,  # never used: live rows carry no canonical vacancy id
            title=row.title,
            employment_type=row.employment_type,
            work_mode=row.work_mode,
            location_text=row.location_text,
            geography_text=getattr(row, "geography_text", None),
            # Live results carry no candidate-restriction evidence, so remote
            # (Denmark) eligibility stays unknown — never inferred from a
            # Danish workplace, country or search region.
            denmark_eligibility=DenmarkEligibility.UNKNOWN,
            field_provenance=provenance,
            # -ordinal: the final tie-break (-identity) then keeps the
            # returned order (first returned first) on full ties.
            identity=-ordinal,
        )
        out.append(
            AssessedLiveRow(
                ordinal=ordinal,
                assessment=assess_vacancy(
                    item,
                    profile,
                    area_municipalities,
                    location_workplace_sources=location_sources,
                    geography_workplace_sources=geography_sources,
                ),
            )
        )
    return out
