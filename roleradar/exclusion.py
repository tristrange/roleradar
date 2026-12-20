"""M09 private read-boundary exclusions (ADR 0009 follow-up, "Source use").

When the first private deployment cannot lawfully serve some RETAINED board
namespaces yet, the owner can withhold them from the private read boundary
with an explicit, validated, deployment-specific list
(`api.private_excluded_namespaces`, valid only in `tailscale-serve` mode and
kept out of Git — real namespace names live only in the git-ignored
`config.toml`). The database is never touched: this is a read/write-time
omission, not a purge.

Semantics (fail closed):

- An occurrence is *tied* to an excluded namespace when its own `source_key`
  is excluded, OR when its typed identity resolves to an excluded board — an
  upstream board claim through the configured per-aggregator per-vendor
  decoder, or a typed ATS posting or application URL, resolved with the SAME registry
  machinery the planner uses (ADR 0006). Claims or
  URLs that do not resolve to a registered board stay inspection evidence and
  do NOT tie the occurrence (ambiguous access is distinguished from permitted
  independent evidence; only resolution ties).
- A vacancy is *excluded* when ANY of its occurrences is tied, or when an
  excluded-source closure fact references it. Because partial filtering could
  let excluded contributions leak (canonical fields resolve from the board
  occurrence, aliases and identity references point at it), the WHOLE vacancy
  is omitted from every private read surface and from every review action;
  unaffected vacancies behave completely normally.
- All surfaces apply the same set at one request snapshot: `GET /jobs` (list,
  views, filters, relevance order, totals, pagination, both availability
  modes), `GET /jobs/{id}` (direct and aliased handles answer 404),
  `GET /catalog/summary` (source/totals/derived counts),
  `GET /ingestion-runs`, `GET /sources[/key]`, the Review list (an excluded
  group is only a content-free, non-actionable reference), review writes and
  Undo, and the live allowlists (config validation already rejects an excluded
  namespace on `[live_lookup].allow` / `search_allow`; the live service guards
  again at runtime).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.orm import Session

from roleradar.catalog.planner import MatchingConfig, asserted_posting_keys
from roleradar.models import SourceOccurrence, VacancyClosureFact
from roleradar.registry import parse_posting_url

if TYPE_CHECKING:
    from roleradar.config import Config


@dataclass(frozen=True)
class PrivateExclusions:
    """Deployment-specific namespaces withheld from the private read boundary.

    `namespaces` are validated configured source keys; `matching` is the
    config-derived registry view (boards, board index, upstream decoders, ATS
    host profiles) used to resolve typed claims/listing identity of OTHER
    providers to a namespace — the same code path the planner uses.
    """

    namespaces: frozenset[str]
    matching: MatchingConfig

    def occurrence_tied(self, occ: SourceOccurrence, mc: MatchingConfig | None = None) -> bool:
        """Whether one occurrence belongs to / resolves to an excluded board."""
        if occ.source_key in self.namespaces:
            return True
        resolved = mc if mc is not None else self.matching
        if any(
            key.domain == "ats_board" and key.scope in self.namespaces
            for key in asserted_posting_keys(occ, resolved)
        ):
            return True
        # The private view also presents application links. A distinct typed
        # link can identify an excluded board while the listing URL stays on
        # the permitted aggregator. This does not change matching evidence.
        if not occ.apply_url or occ.apply_url == occ.listing_url:
            return False
        for profile in resolved.ats_profiles:
            posting = parse_posting_url(profile, occ.apply_url)
            if posting is not None:
                namespace = resolved.resolve_board(profile.vendor, profile.region, posting[0])
                return namespace in self.namespaces
        return False

    def vacancy_ids(self, session: Session) -> frozenset[int]:
        """All vacancy handles tied to an excluded namespace at this snapshot.

        Covers direct occurrences, typed upstream-claim / ATS-URL resolution
        from other providers (merged persisted board bindings included), and
        closure facts attested by an excluded namespace.
        """
        mc = self.matching.with_persisted_boards(session)
        tied: set[int] = set()
        for occ in session.execute(select(SourceOccurrence)).scalars().all():
            if self.occurrence_tied(occ, mc):
                tied.add(occ.vacancy_id)
        if self.namespaces:
            tied.update(
                session.execute(
                    select(VacancyClosureFact.vacancy_id).where(
                        VacancyClosureFact.source_key.in_(self.namespaces)
                    )
                )
                .scalars()
                .all()
            )
        return frozenset(tied)


def excluded_vacancy_ids(session: Session, exclusions: PrivateExclusions | None) -> frozenset[int]:
    """The excluded vacancy set for one request snapshot (empty in local mode)."""
    if exclusions is None or not exclusions.namespaces:
        return frozenset()
    return exclusions.vacancy_ids(session)


def build_private_exclusions(config: Config) -> PrivateExclusions | None:
    """Assemble the runtime exclusion policy from the loaded config.

    Returns None when no exclusions are configured (the ordinary local view)
    or the list is empty. Config validation already guarantees the namespaces
    are known sources, unique, private-mode-only and disjoint from both live
    allowlists.
    """
    namespaces = config.private_excluded_namespaces
    if not namespaces:
        return None
    from roleradar.config import matching_config

    return PrivateExclusions(namespaces=frozenset(namespaces), matching=matching_config(config))
