"""Shared partition planner for vacancy identity (ADR 0004, M03A; ADR 0006, M04A).

One planner serves ingestion, reconciliation, operator corrections and purge,
so equivalent current facts and rejections always produce the same memberships
regardless of ingestion order:

1. Every occurrence gets its asserted posting keys from supported evidence,
   resolved through the typed employer/board registry (ADR 0006):
   - its own source namespace, ONLY when that namespace is a registered board
     binding (config registry merged with the durable `board_bindings` rows —
     a similar-looking unregistered key asserts no board identity);
   - an upstream board claim, ONLY through an explicit per-aggregator
     per-vendor decoder (``[[matching.upstream_claims]]``) whose
     ``<tenant>:<id>`` parses under the vendor profile AND resolves to exactly
     one registered board (a regionless claim never resolves for a multi-region
     vendor such as Lever — even with exactly one matching registered board —
     and stays inspection evidence);
   - a typed ATS posting URL on a registered vendor posting host, strictly
     validated (entire ID segment, exact host, https, no credentials/port,
     allowed route shape; tracking query and the evidenced apply-route
     variant canonicalized) and resolved to the exact registered
     tenant/region board;
   - or a canonical listing URL that passes the configured posting-level
     allowlist (ADR 0003) on a non-provider host. The generic fallback NEVER
     applies on an ATS posting host, so it cannot evade the registry.
   Sources with ``auto_match = false`` (e.g. Himalayas, whose URL-shaped
   external ID must be erased and has no permitted durable key) contribute no
   cross-source keys at all.
2. Occurrences sharing a posting key form candidate edges. An occurrence that
   asserts incompatible posting keys (e.g. an Ashby mirror claiming posting A
   while its verified posting URL identifies posting B) is excluded from
   automatic linking.
3. Directly rejected pairs are not linked. Any remaining component that still
   connects both ends of a rejection (transitive bridge) or contains
   incompatible keys abstains and is materialized as individual unresolved
   occurrences. Existing group membership alone is never a positive edge.
4. Groups are materialized with stable handles: a merge keeps the survivor by
   earliest handle creation then ID; absorbed handles stay resolvable through
   `vacancy_aliases`; a split keeps the active handle with its anchor, restores
   eligible absorbed handles for the other components and allocates new
   handles where needed; an emptied group leaves a content-free handle.

Everything is built from stable occurrence keys (source_key, external_id) —
never insertion order or row IDs — so the plan is deterministic.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from roleradar.config import DEFAULT_CANONICAL_URL_PATTERNS
from roleradar.models import (
    AliasState,
    MatchEdge,
    MatchRejection,
    SourceOccurrence,
    Vacancy,
    VacancyAlias,
    VacancyState,
    canonical_pair,
)
from roleradar.registry import (
    VENDOR_PROFILES,
    BoardRef,
    PostingHostProfile,
    merge_persisted_boards,
    parse_posting_url,
    persisted_board_refs,
)

RULE_VERSION = "m04a.1"

_DEFAULT_URL_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p) for p in DEFAULT_CANONICAL_URL_PATTERNS
)

_KEY_RULE = {
    "ats_board": "upstream_board_id",
    "canonical_url": "canonical_listing_url",
    "ats_posting": "ats_posting_url",
}


def host_of(url: str) -> str | None:
    try:
        host = urlsplit(url).hostname
    except ValueError:
        return None
    return host.lower() if host else None


@dataclass(frozen=True)
class UpstreamClaimDecoder:
    """One explicit per-aggregator per-vendor upstream-claim decoder (ADR 0006).

    Parses a ``<tenant>:<id>`` claim under the vendor's selector/ID profiles.
    The claim only becomes identity evidence when it resolves to exactly one
    registered board (see MatchingConfig.resolve_board_any_region).
    """

    aggregator: str
    vendor: str
    tenant_pattern: re.Pattern[str]
    id_pattern: re.Pattern[str]

    def parse(self, claim: str) -> tuple[str, str] | None:
        tenant, sep, ident = claim.partition(":")
        if not sep or not tenant or not ident or ":" in ident:
            return None
        if self.tenant_pattern.fullmatch(tenant) is None:
            return None
        if self.id_pattern.fullmatch(ident) is None:
            return None
        return tenant, ident


@dataclass(frozen=True)
class MatchingConfig:
    """Everything the planner needs, assembled once per entry point."""

    provider_hosts: frozenset[str] = frozenset()
    # None means the built-in posting-level patterns (ADR 0003).
    canonical_url_patterns: tuple[re.Pattern[str], ...] | None = None
    # Typed ATS posting-host profiles from the registered vendor profiles
    # (ADR 0006): strict host boundary, typed tenant/id route per region.
    ats_profiles: tuple[PostingHostProfile, ...] = ()
    # None means every source is matchable; otherwise only these source keys.
    matchable_sources: frozenset[str] | None = None
    # Source keys explicitly excluded from automatic matching (auto_match =
    # false while their source entry exists). Persisted board bindings never
    # re-add these (ADR 0006 preservation respects explicit exclusions).
    non_matchable_sources: frozenset[str] = frozenset()
    # Registered board bindings: namespace -> BoardRef (config registry; the
    # planner merges the durable persisted bindings over these).
    boards: Mapping[str, BoardRef] = field(default_factory=dict)
    # (vendor, region, tenant) -> namespace; validated unique in the registry.
    board_index: Mapping[tuple[str, str, str], str] = field(default_factory=dict)
    # Explicit upstream-claim decoders (per aggregator + vendor).
    upstream_decoders: tuple[UpstreamClaimDecoder, ...] = ()
    # Configured source key -> ATS vendor served by that source's provider
    # kind (None for non-ATS sources). Validated against durable board
    # bindings under the writer lock before any request or write (ADR 0006).
    source_vendors: Mapping[str, str | None] = field(default_factory=dict)

    def resolve_board(self, vendor: str, region: str, tenant: str) -> str | None:
        """The one registered namespace for (vendor, region, tenant), if any."""
        return self.board_index.get((vendor, region, tenant))

    def resolve_board_any_region(self, vendor: str, tenant: str) -> str | None:
        """Unique registered namespace for (vendor, tenant) across regions.

        A regionless upstream claim is ambiguous whenever the vendor has
        more than one documented data plane (e.g. Lever global vs EU): it
        then resolves to None and stays inspection evidence — EVEN IF exactly
        one matching board is currently registered, because the same tenant
        string may exist in the other plane and a regionless claim carries no
        trusted regional context (ADR 0006; M04B1). Only vendors with a
        single documented region (e.g. Ashby, global) may resolve a
        regionless claim, and only to a unique registered namespace.
        """
        profile = VENDOR_PROFILES.get(vendor)
        if profile is not None and len(profile.regions) > 1:
            return None
        matches = {
            ns for (v, _region, t), ns in self.board_index.items() if v == vendor and t == tenant
        }
        if len(matches) == 1:
            return next(iter(matches))
        return None

    def with_persisted_boards(self, session: Session) -> MatchingConfig:
        """Merge the durable `board_bindings` rows over the config view.

        A persisted binding is authoritative for its namespace, so pausing,
        blocking, retiring or removing a board from the config never changes
        identity resolution of its already-collected data (ADR 0006).

        A retained board also keeps its MATCHING eligibility when its fetch
        config (source entry) was removed: persisted namespaces stay matchable
        unless they are explicitly excluded (auto_match = false). Matching
        eligibility is therefore preserved separately from fetch configuration.
        """
        persisted = persisted_board_refs(session)
        if not persisted:
            return self
        boards, index = merge_persisted_boards(self.boards, persisted)
        matchable = self.matchable_sources
        if matchable is not None:
            retained = frozenset(persisted) - self.non_matchable_sources
            matchable = frozenset(matchable | retained)
        return replace(self, boards=boards, board_index=index, matchable_sources=matchable)


@dataclass(frozen=True, order=True)
class OccKey:
    """Stable occurrence reference: provider namespace + external ID."""

    source: str
    external_id: str

    def __str__(self) -> str:
        return f"{self.source}:{self.external_id}"


@dataclass(frozen=True, order=True)
class PostingKey:
    """One asserted posting identity: (domain, scope, identifier)."""

    domain: str  # "ats_board" | "canonical_url" | "ats_posting"
    scope: str  # board namespace, "" for URLs, "vendor:tenant" for non-board ATS
    ident: str  # posting ID or full canonical URL


@dataclass(frozen=True)
class CandidateEdge:
    a: OccKey
    b: OccKey
    rule: str
    key: PostingKey


@dataclass(frozen=True)
class Group:
    """One planned partition: members (sorted) plus its accepted edges."""

    members: tuple[OccKey, ...]
    edges: tuple[CandidateEdge, ...] = ()
    abstained: bool = False
    reason: str | None = None


@dataclass
class Plan:
    groups: list[Group] = field(default_factory=list)
    # Rejected pairs that WERE candidate edges (blocked links), for inspection.
    blocked: list[CandidateEdge] = field(default_factory=list)


def _valid_https_url(url: str) -> bool:
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return parts.scheme == "https" and bool(parts.hostname)


def _posting_keys(occ: SourceOccurrence, mc: MatchingConfig) -> tuple[frozenset[PostingKey], bool]:
    """Asserted posting keys for one occurrence, plus an incompatibility flag.

    M04A (ADR 0006): all board identity resolves through the registry — the
    source namespace only asserts a board when registered, upstream claims
    only through an explicit decoder with a unique registered resolution, and
    ATS posting URLs only through the typed vendor host profiles with strict
    validation. An occurrence asserting two different strong (ATS) posting
    keys — e.g. an Ashby mirror whose upstream claim says posting A while its
    verified posting URL parses to posting B — is incompatible and excluded
    from automatic linking.
    """
    keys: set[PostingKey] = set()
    # 1. The occurrence's own namespace, only when registered as a board.
    if occ.source_key in mc.boards:
        # One registered namespace identifies exactly one verified board.
        keys.add(PostingKey("ats_board", occ.source_key, occ.external_id))
    # 2. Upstream board claims via explicit per-aggregator per-vendor decoders.
    if occ.upstream_source and occ.upstream_external_id:
        for decoder in mc.upstream_decoders:
            if decoder.aggregator != occ.source_key or decoder.vendor != occ.upstream_source:
                continue
            parsed = decoder.parse(occ.upstream_external_id)
            if parsed is None:
                continue
            tenant, ident = parsed
            namespace = mc.resolve_board_any_region(decoder.vendor, tenant)
            if namespace is not None:
                keys.add(PostingKey("ats_board", namespace, ident))
    # 3. Typed ATS posting URLs on registered vendor posting hosts.
    url = occ.listing_url
    if url and _valid_https_url(url):
        host = host_of(url)
        profile = next((p for p in mc.ats_profiles if p.host == host), None) if host else None
        if profile is not None:
            parsed = parse_posting_url(profile, url)
            if parsed is not None:
                tenant, ident = parsed
                namespace = mc.resolve_board(profile.vendor, profile.region, tenant)
                if namespace is not None:
                    keys.add(PostingKey("ats_board", namespace, ident))
            # ATS posting hosts never fall through to the generic canonical
            # URL fallback: a generic pattern cannot evade the registry.
        elif host is not None and host not in mc.provider_hosts:
            # Generic canonical URL allowlist (ADR 0003): posting-level shape
            # AND host not owned by a configured provider (aggregator and
            # redirect hosts never merge). An explicitly EMPTY pattern list
            # disables URL-based matching entirely.
            patterns = (
                _DEFAULT_URL_PATTERNS
                if mc.canonical_url_patterns is None
                else mc.canonical_url_patterns
            )
            if any(p.match(url) for p in patterns):
                keys.add(PostingKey("canonical_url", "", url))
    strong = {(k.domain, k.scope, k.ident) for k in keys if k.domain != "canonical_url"}
    incompatible = len(strong) > 1
    return frozenset(keys), incompatible


def asserted_posting_keys(occ: SourceOccurrence, mc: MatchingConfig) -> frozenset[PostingKey]:
    """Public read-only view of one occurrence's asserted posting keys.

    Exactly the rule resolution the planner computes (ADR 0006): the own
    namespace when registered as a board, typed upstream claims through the
    explicit decoders, and typed ATS posting URLs — never the generic
    canonical-URL fallback on an ATS host. Used by the M09C private
    read-boundary exclusion to decide whether another provider's occurrence
    resolves to an excluded board namespace.
    """
    return _posting_keys(occ, mc)[0]


def plan_catalog(session: Session, mc: MatchingConfig) -> Plan:
    """Compute the full deterministic partition of the catalog (read-only)."""
    # Durable bindings win over the config view for their namespaces (ADR 0006).
    mc = mc.with_persisted_boards(session)
    occurrences = (
        session.execute(
            select(SourceOccurrence).order_by(
                SourceOccurrence.source_key, SourceOccurrence.external_id
            )
        )
        .scalars()
        .all()
    )
    facts: dict[OccKey, tuple[int, int, frozenset[PostingKey], bool]] = {}
    for occ in occurrences:
        key = OccKey(occ.source_key, occ.external_id)
        if mc.matchable_sources is not None and occ.source_key not in mc.matchable_sources:
            facts[key] = (occ.id, occ.vacancy_id, frozenset(), False)
        else:
            keys, incompatible = _posting_keys(occ, mc)
            facts[key] = (occ.id, occ.vacancy_id, keys, incompatible)

    rejections = session.execute(select(MatchRejection)).scalars().all()
    rejected: set[tuple[OccKey, OccKey]] = set()
    for r in rejections:
        (pa, pb) = canonical_pair(r.a_source, r.a_external_id, r.b_source, r.b_external_id)
        rejected.add((OccKey(pa[0], pa[1]), OccKey(pb[0], pb[1])))

    by_key: dict[PostingKey, list[OccKey]] = {}
    for key, (_, _, posting_keys, _) in facts.items():
        for pk in posting_keys:
            by_key.setdefault(pk, []).append(key)

    parent: dict[OccKey, OccKey] = {k: k for k in facts}

    def find(x: OccKey) -> OccKey:
        root = x
        while parent[root] != root:
            root = parent[root]
        while parent[x] != root:
            parent[x], x = root, parent[x]
        return root

    def union(a: OccKey, b: OccKey) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    accepted: dict[tuple[OccKey, OccKey], CandidateEdge] = {}
    blocked: list[CandidateEdge] = []
    for pk in sorted(by_key):
        members = sorted(by_key[pk])
        rule = _KEY_RULE[pk.domain]
        for i in range(len(members)):
            for j in range(i + 1, len(members)):
                a, b = members[i], members[j]
                edge = CandidateEdge(a, b, rule, pk)
                if (a, b) in rejected:
                    blocked.append(edge)
                    continue
                union(a, b)
                accepted[(a, b)] = edge

    components: dict[OccKey, list[OccKey]] = {}
    for key in facts:
        components.setdefault(find(key), []).append(key)

    groups: list[Group] = []
    for root in sorted(components):
        members = sorted(components[root])
        member_set = set(members)
        reason: str | None = None
        if len(members) > 1 and any(facts[m][3] for m in members):
            reason = "incompatible_keys"
        elif len(members) > 1:
            for a, b in rejected:
                if a in member_set and b in member_set:
                    reason = "rejected_pair"
                    break
        if reason is not None:
            # Abstain: materialize the ambiguous residual component as
            # individual unresolved occurrences.
            for m in members:
                groups.append(Group(members=(m,), abstained=True, reason=reason))
            continue
        edges = tuple(
            sorted(
                (e for e in accepted.values() if e.a in member_set and e.b in member_set),
                key=lambda e: (e.a, e.b),
            )
        )
        groups.append(Group(members=tuple(members), edges=edges))
    return Plan(groups=groups, blocked=blocked)


@dataclass
class PlanStats:
    groups_total: int = 0
    unchanged: int = 0
    merges: int = 0
    splits: int = 0
    abstains: int = 0
    aliases_created: int = 0
    handles_restored: int = 0
    handles_content_free: int = 0
    occurrences_moved: int = 0
    edges_written: int = 0
    edges_removed: int = 0


def _edge_evidence(edge: CandidateEdge) -> dict[str, object]:
    """Typed minimal evidence payload: rule, version context and the posting
    key. Never snapshots, never restricted (URL-shaped) endpoints."""
    evidence: dict[str, object] = {
        "rule": edge.rule,
        "key_domain": edge.key.domain,
        "key_scope": edge.key.scope,
    }
    if edge.key.domain == "canonical_url":
        evidence["url"] = edge.key.ident
    else:
        evidence["posting_id"] = edge.key.ident
    return evidence


def apply_plan(session: Session, plan: Plan, mc: MatchingConfig, now: datetime) -> PlanStats:
    """Materialize a plan: membership, stable handles, aliases, evidence edges,
    and refreshed projections for both gained and lost members. Writes only
    changed groups; the caller owns the transaction (writer lock)."""
    from roleradar.catalog.service import refresh_vacancy

    stats = PlanStats(groups_total=len(plan.groups))
    occ_rows = {
        OccKey(o.source_key, o.external_id): o
        for o in session.execute(select(SourceOccurrence)).scalars().all()
    }
    id_to_key = {o.id: OccKey(o.source_key, o.external_id) for o in occ_rows.values()}
    vac_rows = {v.id: v for v in session.execute(select(Vacancy)).scalars().all()}
    current_members: dict[int, set[OccKey]] = {}
    for key, occ in occ_rows.items():
        current_members.setdefault(occ.vacancy_id, set()).add(key)

    groups_by_vac: dict[int, list[Group]] = {}
    for group in plan.groups:
        for v in {occ_rows[m].vacancy_id for m in group.members if m in occ_rows}:
            groups_by_vac.setdefault(v, []).append(group)

    # Phase 1: assign each plan group a target handle. Split-keeper handles are
    # reserved first so a vacancy can never be the target of two plan groups.
    group_target: dict[int, int] = {}
    absorbed: dict[int, int] = {}  # old vacancy id -> survivor
    content_free: list[int] = []
    affected: set[int] = set()
    split_vacs: set[int] = set()
    keeper_of: dict[int, Group] = {}  # split vacancy id -> keeper plan group
    for v, groups_v in groups_by_vac.items():
        if len(groups_v) > 1:
            split_vacs.add(v)
            affected.add(v)
            anchor_key = id_to_key.get(vac_rows[v].anchor_occurrence_id or -1)
            keeper = next(
                (g for g in groups_v if anchor_key is not None and anchor_key in set(g.members)),
                None,
            )
            if keeper is not None:
                keeper_of[v] = keeper
            elif v not in content_free:
                # Lost anchor: the old handle stays as a content-free
                # unresolved reference; no plan group keeps it.
                content_free.append(v)
    for group in sorted(plan.groups, key=lambda g: g.members[0]):
        members = set(group.members)
        # Vacancies reserved as ANOTHER group's split keeper are not available
        # to this group (a vacancy can never be the target of two plan groups).
        existing = sorted(
            {
                occ_rows[m].vacancy_id
                for m in group.members
                if m in occ_rows and keeper_of.get(occ_rows[m].vacancy_id, group) is group
            }
        )
        if not existing:
            # Every current handle of this group is reserved elsewhere (or the
            # group has no rows yet): allocate a fresh handle.
            handle, restored = _allocate_handle(session, group, occ_rows, now, restore_from=members)
            if restored:
                stats.handles_restored += 1
            group_target[id(group)] = handle
            affected.add(handle)
            continue
        if len(existing) == 1 and current_members[existing[0]] == members:
            # Membership unchanged. Still repair stored evidence when it does
            # not match the accepted plan edges (e.g. a migrated group whose
            # legacy edge was a self-edge and was scrubbed): legacy membership
            # alone must not be the only thing holding the group together.
            # The comparison includes the typed evidence payload, so stored
            # match evidence is also refreshed when the endpoints and rule
            # remain unchanged but the underlying evidence changed (e.g. a
            # canonical listing URL was re-issued).
            v0 = existing[0]
            stored_keys = {
                (
                    e.a_source,
                    e.a_external_id,
                    e.b_source,
                    e.b_external_id,
                    e.rule,
                    json.dumps(e.evidence, sort_keys=True),
                )
                for e in session.execute(
                    select(MatchEdge).where(MatchEdge.vacancy_id == v0)
                ).scalars()
            }
            planned_keys = {
                (pa[0], pa[1], pb[0], pb[1], e.rule, json.dumps(_edge_evidence(e), sort_keys=True))
                for e in group.edges
                for (pa, pb) in [
                    canonical_pair(e.a.source, e.a.external_id, e.b.source, e.b.external_id)
                ]
            }
            if stored_keys == planned_keys:
                stats.unchanged += 1
                continue
            group_target[id(group)] = v0
            affected.add(v0)
            continue
        if len(existing) > 1:
            # Merge: survivor by earliest handle creation, then lowest ID.
            survivor = min(existing, key=lambda v: (vac_rows[v].created_at, v))
            group_target[id(group)] = survivor
            for v in existing:
                if v != survivor:
                    absorbed[v] = survivor
            stats.merges += 1
            affected.update(existing)
            continue
        v = existing[0]
        if keeper_of.get(v) is group:
            # Split keeper: the component holding the anchor keeps the handle.
            group_target[id(group)] = v
            continue
        groups_v = groups_by_vac[v]
        if len(groups_v) == 1:
            # The group absorbs members into this existing handle (e.g. B joins
            # C's handle while A keeps the split-off anchor's handle): the
            # destination projection must be refreshed too.
            group_target[id(group)] = v
            affected.add(v)
            continue
        # Non-keeper component of a split: restore an eligible absorbed
        # handle whose anchor survives here, or allocate a new one.
        handle, restored = _allocate_handle(session, group, occ_rows, now, restore_from=members)
        if restored:
            stats.handles_restored += 1
        group_target[id(group)] = handle
        affected.add(handle)

    # Phase 2: move members and rewrite evidence edges per changed group.
    for group in plan.groups:
        target = group_target.get(id(group))
        if target is None:
            continue
        for member in group.members:
            occ_row = occ_rows.get(member)
            if occ_row is not None and occ_row.vacancy_id != target:
                occ_row.vacancy_id = target
                stats.occurrences_moved += 1
        remove_ids = {target} | {v for v, s in absorbed.items() if s == target}
        _write_edges(session, group, target, now, stats, remove_ids=remove_ids)
    # Edges of content-free handles are removed outright (no target group).
    for v in content_free:
        removed = (
            session.execute(select(MatchEdge).where(MatchEdge.vacancy_id == v)).scalars().all()
        )
        stats.edges_removed += len(removed)
        for edge in removed:
            session.delete(edge)
    session.flush()

    # Phase 3: absorb emptied handles as aliases, empty content-free handles.
    for v, survivor in sorted(absorbed.items()):
        old = vac_rows[v]
        session.add(
            VacancyAlias(
                old_vacancy_id=v,
                current_vacancy_id=survivor,
                anchor_occurrence_id=old.anchor_occurrence_id,
                state="resolvable",
                created_at=now,
            )
        )
        for alias in session.execute(
            select(VacancyAlias).where(VacancyAlias.current_vacancy_id == v)
        ).scalars():
            alias.current_vacancy_id = survivor
        stats.aliases_created += 1
        session.delete(old)
    for v in content_free:
        _empty_handle(session, vac_rows[v])
        stats.handles_content_free += 1
    session.flush()

    stats.splits = len(split_vacs)
    stats.abstains = sum(1 for g in plan.groups if g.abstained)
    for vac_id in sorted(affected | set(absorbed) | set(content_free)):
        vacancy = session.get(Vacancy, vac_id)
        if vacancy is not None:
            session.refresh(vacancy, attribute_names=["occurrences"])
            refresh_vacancy(vacancy)
    session.flush()
    return stats


def _allocate_handle(
    session: Session,
    group: Group,
    occ_rows: dict[OccKey, SourceOccurrence],
    now: datetime,
    *,
    restore_from: set[OccKey],
) -> tuple[int, bool]:
    """Allocate a handle for a split-off component: restore an eligible
    absorbed handle whose anchor survives in this component, else a new one.
    Returns (vacancy id, restored_from_alias)."""
    anchor_ids = {occ_rows[m].id for m in restore_from if m in occ_rows}
    if anchor_ids:
        # Only an unambiguous (resolvable) absorbed handle may be restored: a
        # review-needed or content-free alias must never be resurrected as a
        # split destination.
        alias = (
            session.execute(
                select(VacancyAlias)
                .where(
                    VacancyAlias.anchor_occurrence_id.in_(sorted(anchor_ids)),
                    VacancyAlias.state == AliasState.RESOLVABLE.value,
                )
                .order_by(VacancyAlias.old_vacancy_id)
                .limit(1)
            )
            .scalars()
            .first()
        )
        if alias is not None:
            vacancy = Vacancy(
                id=alias.old_vacancy_id,
                title=None,
                state=VacancyState.ACTIVE,
                anchor_occurrence_id=alias.anchor_occurrence_id,
                created_at=alias.created_at,
                updated_at=now,
            )
            session.add(vacancy)
            session.delete(alias)
            session.flush()
            return int(alias.old_vacancy_id), True
    vacancy = Vacancy(title=None, state=VacancyState.ACTIVE, created_at=now, updated_at=now)
    session.add(vacancy)
    session.flush()
    anchor = min(
        (occ_rows[m] for m in group.members if m in occ_rows),
        key=lambda o: (o.first_observed_at, o.id),
    )
    vacancy.anchor_occurrence_id = anchor.id
    return int(vacancy.id), False


def _empty_handle(session: Session, vacancy: Vacancy) -> None:
    """Leave only a permitted content-free handle: no lawful content survives."""
    vacancy.state = VacancyState.CONTENT_FREE
    vacancy.title = None
    vacancy.employer_label = None
    vacancy.location_text = None
    vacancy.employment_type = None
    vacancy.geography_text = None
    from roleradar.domain import DenmarkEligibility, WorkMode

    vacancy.work_mode = WorkMode.UNKNOWN
    vacancy.denmark_eligibility = DenmarkEligibility.UNKNOWN
    vacancy.eligibility_evidence = None
    vacancy.field_provenance = None
    vacancy.first_discovered_at = None
    vacancy.anchor_occurrence_id = None
    session.flush()


def _write_edges(
    session: Session,
    group: Group,
    target_vacancy_id: int,
    now: datetime,
    stats: PlanStats,
    *,
    remove_ids: set[int],
) -> None:
    remove = set(remove_ids) | {target_vacancy_id}
    removed = (
        session.execute(select(MatchEdge).where(MatchEdge.vacancy_id.in_(sorted(remove))))
        .scalars()
        .all()
        if remove
        else []
    )
    stats.edges_removed += len(removed)
    for edge in removed:
        session.delete(edge)
    # Flush deletes before inserts: SQLAlchemy's unit of work would otherwise
    # flush the new edge rows before the deleted ones and trip the unique
    # constraint within the same transaction.
    session.flush()
    for e in group.edges:
        (a_source, a_external), (b_source, b_external) = canonical_pair(
            e.a.source, e.a.external_id, e.b.source, e.b.external_id
        )
        session.add(
            MatchEdge(
                vacancy_id=target_vacancy_id,
                a_source=a_source,
                a_external_id=a_external,
                b_source=b_source,
                b_external_id=b_external,
                rule=e.rule,
                rule_version=RULE_VERSION,
                evidence=_edge_evidence(e),
                created_at=now,
            )
        )
        stats.edges_written += 1
    session.flush()


def reconcile(session: Session, mc: MatchingConfig, now: datetime) -> PlanStats:
    """Full-catalog deterministic repartition (ingest-independent)."""
    return apply_plan(session, plan_catalog(session, mc), mc, now)


# ---------------------------------------------------------------------------
# Operator corrections
# ---------------------------------------------------------------------------


def parse_occ_ref(ref: str) -> OccKey:
    source, sep, external_id = ref.partition(":")
    if not sep or not source or not external_id:
        raise ValueError(f"occurrence reference must be 'source:external_id', got {ref!r}")
    return OccKey(source, external_id)


def add_rejection(
    session: Session, a: OccKey, b: OccKey, now: datetime, *, kind: str = "pair"
) -> MatchRejection:
    """Record a durable unordered pair rejection (idempotent)."""
    (pa, pb) = canonical_pair(a.source, a.external_id, b.source, b.external_id)
    existing = session.execute(
        select(MatchRejection).where(
            MatchRejection.a_source == pa[0],
            MatchRejection.a_external_id == pa[1],
            MatchRejection.b_source == pb[0],
            MatchRejection.b_external_id == pb[1],
        )
    ).scalar_one_or_none()
    if existing is not None:
        return existing
    rejection = MatchRejection(
        a_source=pa[0],
        a_external_id=pa[1],
        b_source=pb[0],
        b_external_id=pb[1],
        kind=kind,
        created_at=now,
    )
    session.add(rejection)
    session.flush()
    return rejection


def reject_pair(
    session: Session, a: OccKey, b: OccKey, mc: MatchingConfig, now: datetime
) -> tuple[MatchRejection, PlanStats]:
    """Persist a pair rejection and replan in one transaction."""
    rejection = add_rejection(session, a, b, now)
    stats = reconcile(session, mc, now)
    return rejection, stats


def reverse_edge(
    session: Session, edge_id: int, mc: MatchingConfig, now: datetime
) -> tuple[MatchRejection, PlanStats]:
    """Reverse a current match decision by recording the corresponding durable
    rejection and replanning. The edge's typed endpoints are explicit; an old
    match ID without verified endpoints is refused (the caller must supply
    explicit occurrence endpoints or a reviewed partition)."""
    edge = session.get(MatchEdge, edge_id)
    if edge is None:
        raise ValueError(
            f"match {edge_id} not found or lacks verified endpoints; supply explicit "
            "occurrence endpoints (matches reject A B) or a reviewed partition (matches split)"
        )
    a = OccKey(edge.a_source, edge.a_external_id)
    b = OccKey(edge.b_source, edge.b_external_id)
    return reject_pair(session, a, b, mc, now)


def split_group(
    session: Session,
    vacancy_id: int,
    side_a: list[OccKey],
    side_b: list[OccKey],
    mc: MatchingConfig,
    now: datetime,
) -> PlanStats:
    """Reviewed two-way partition correction: record every cross-pair as a
    durable rejection so coherent same-side links survive and the split can
    never be re-applied automatically. Repeating a correction is safe."""
    vacancy = session.get(Vacancy, vacancy_id)
    if vacancy is None:
        raise ValueError(f"unknown vacancy {vacancy_id}")
    members = {OccKey(o.source_key, o.external_id) for o in vacancy.occurrences}
    set_a, set_b = set(side_a), set(side_b)
    if set_a & set_b:
        raise ValueError("partition sides overlap")
    if set_a | set_b != members:
        raise ValueError(
            "partition must cover exactly the group's members; "
            f"missing={sorted(members - set_a - set_b)} extra={sorted((set_a | set_b) - members)}"
        )
    for a in sorted(set_a):
        for b in sorted(set_b):
            add_rejection(session, a, b, now, kind="partition")
    return reconcile(session, mc, now)


def inspect_group(session: Session, vacancy_id: int, mc: MatchingConfig) -> dict[str, object]:
    """Local inspection of one handle: members, accepted edges with their
    evidence rule, blocked (rejected) candidate edges, abstentions and alias
    outcomes. Permitted underlying evidence is shown deliberately here (local
    operator surface), never in ordinary logs."""
    vacancy = session.get(Vacancy, vacancy_id)
    if vacancy is None:
        alias = session.get(VacancyAlias, vacancy_id)
        if alias is None:
            raise ValueError(f"unknown vacancy or alias {vacancy_id}")
        vacancy_id = alias.current_vacancy_id or vacancy_id
        vacancy = session.get(Vacancy, vacancy_id)
        if vacancy is None:
            raise ValueError(f"alias {vacancy_id} is not currently resolvable (review needed)")
    members = [
        OccKey(o.source_key, o.external_id) for o in sorted(vacancy.occurrences, key=lambda o: o.id)
    ]
    edges = [
        {
            "id": e.id,
            "rule": e.rule,
            "rule_version": e.rule_version,
            "a": f"{e.a_source}:{e.a_external_id}",
            "b": f"{e.b_source}:{e.b_external_id}",
            "evidence": e.evidence,
            "created_at": e.created_at.isoformat(),
        }
        for e in session.execute(
            select(MatchEdge).where(MatchEdge.vacancy_id == vacancy.id).order_by(MatchEdge.id)
        ).scalars()
    ]
    plan = plan_catalog(session, mc)
    member_set = set(members)
    related_groups = [
        {
            "members": [str(m) for m in g.members],
            "abstained": g.abstained,
            "reason": g.reason,
            "edges": len(g.edges),
        }
        for g in plan.groups
        if member_set & set(g.members)
    ]
    blocked = [
        {
            "a": str(e.a),
            "b": str(e.b),
            "rule": e.rule,
            "key": [e.key.domain, e.key.scope, e.key.ident],
        }
        for e in plan.blocked
        if e.a in member_set or e.b in member_set
    ]
    aliases = [
        {
            "old_vacancy_id": a.old_vacancy_id,
            "current_vacancy_id": a.current_vacancy_id,
            "state": a.state,
        }
        for a in session.execute(
            select(VacancyAlias)
            .where(
                (VacancyAlias.current_vacancy_id == vacancy.id)
                | (VacancyAlias.old_vacancy_id == vacancy.id)
            )
            .order_by(VacancyAlias.old_vacancy_id)
        ).scalars()
    ]
    return {
        "vacancy_id": vacancy.id,
        "state": vacancy.state.value,
        "anchor_occurrence_id": vacancy.anchor_occurrence_id,
        "first_discovered_at": vacancy.first_discovered_at.isoformat()
        if vacancy.first_discovered_at
        else None,
        "members": [str(m) for m in members],
        "edges": edges,
        "blocked": blocked,
        "related_plan_groups": related_groups,
        "aliases": aliases,
    }
