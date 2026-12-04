"""Typed employer and board registry (ADR 0006, M04A).

A reviewed, credential-free registry in configuration binds each RoleRadar
source namespace to exactly one verified upstream board dataset:

- An **employer** has a stable opaque key, a display name, optional
  aliases/brands (display, search and evaluation only — never vacancy
  matching) and dated evidence. Distinct employers can share a label.
- A **board** has a unique namespace, an employer key, a vendor, an exact
  tenant/site token, a region/data plane, an endpoint family and an optional
  additional site selector. One namespace identifies one verified upstream
  dataset; a display URL, language or country filter cannot redefine it.
- PostgreSQL durably persists the binding of every namespace that has
  collected data (`board_bindings`), so a later config edit cannot attach
  existing occurrences or ledger history to another board. Bindings are
  immutable after acquisition: reassigning a populated namespace stops with
  an actionable diagnostic BEFORE any provider request or catalog mutation.

Identity resolution (planner, typed ATS URLs, aggregator upstream claims)
goes through the same registry: a source namespace asserts a board identity
only when registered; a similar-looking unregistered key asserts nothing.
Vendor posting-host profiles validate typed ATS posting URLs strictly
(entire ID segment, strict host boundary, no credentials/port, allowed route
shape; tracking query and the evidenced apply-route variant are canonicalized
under the profile). The generic canonical-URL fallback never applies on ATS
posting hosts, so it cannot evade the registry mapping.

The Greenhouse vendor profile is registered for compatibility with the M04B2
adapter but has no adapter yet: its registry entries can never be enabled,
and its upstream claims stay inert (no decoder configured). The Lever
profile has the M04B1 adapter (`lever`); Lever upstream claims still stay
inert because a regionless claim is ambiguous across data planes and no
independently verified aggregator contract with regional evidence exists.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from roleradar.models import BoardBinding, BoardCoverage, IngestionRun, SourceOccurrence

BINDING_RULE_VERSION = "m04a.1"

# Board adoption states (docs/SOURCES.md). Only "enabled" may run unattended;
# every state keeps its durable identity binding once bound, so turning a
# board off or retiring it never detaches lawful match evidence.
BOARD_STATES = frozenset({"enabled", "staged", "lookup-only", "blocked", "retired"})

_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,49}$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class BoardBindingConflictError(Exception):
    """A populated namespace's durable binding conflicts with the reviewed
    registry. Raised BEFORE any provider request or catalog mutation; the
    message is actionable (which namespace, stored tuple, configured tuple)."""


# ---------------------------------------------------------------------------
# Vendor endpoint profiles (typed ATS). Registering a profile here does NOT
# implement the adapter: `adapter_kind` is None until an adapter exists, and
# config validation refuses to enable a board of a vendor without one.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PostingHostProfile:
    """One verified public ATS posting host: vendor + region + typed route.

    `pattern` matches the canonical URL WITHOUT query/fragment and must define
    named groups `tenant` and `id`. The entire ID segment is validated by the
    pattern; the host boundary is strict (exact hostname, no subdomain, no
    port, no credentials, https only).
    """

    vendor: str
    host: str
    region: str
    pattern: re.Pattern[str]


@dataclass(frozen=True)
class EndpointProfile:
    """One supported endpoint family: API origin(s) per region + path shape."""

    family: str
    origins: Mapping[str, str]  # region -> API origin (no trailing slash)
    path_template: str  # e.g. "/{tenant}"


@dataclass(frozen=True)
class VendorProfile:
    name: str
    families: Mapping[str, EndpointProfile]
    regions: frozenset[str]
    tenant_pattern: re.Pattern[str]  # fullmatch on the exact dataset selector
    id_pattern: re.Pattern[str]  # fullmatch on the posting ID
    posting_hosts: tuple[PostingHostProfile, ...]
    # Provider adapter kind implementing this vendor, or None when no adapter
    # exists yet (M04B Lever/Greenhouse stay inert until then).
    adapter_kind: str | None


def _ashby_posting_host() -> PostingHostProfile:
    return PostingHostProfile(
        vendor="ashby",
        host="jobs.ashbyhq.com",
        region="global",
        # jobs.ashbyhq.com/<tenant>/<uuid> (+ the evidenced /apply route).
        # Query strings are tracking parameters and are canonicalized away.
        pattern=re.compile(
            r"^https://jobs\.ashbyhq\.com/(?P<tenant>[a-z0-9][a-z0-9-]*)"
            r"/(?P<id>[0-9a-fA-F-]{36})(?:/apply)?$"
        ),
    )


VENDOR_PROFILES: Mapping[str, VendorProfile] = {
    "ashby": VendorProfile(
        name="ashby",
        families={
            "posting-api": EndpointProfile(
                family="posting-api",
                origins={"global": "https://api.ashbyhq.com/posting-api/job-board"},
                path_template="/{tenant}",
            )
        },
        regions=frozenset({"global"}),
        tenant_pattern=re.compile(r"[a-z0-9][a-z0-9-]*"),
        id_pattern=re.compile(r"[0-9a-fA-F-]{36}"),
        posting_hosts=(_ashby_posting_host(),),
        adapter_kind="ashby",
    ),
    "greenhouse": VendorProfile(
        name="greenhouse",
        families={
            "board-api": EndpointProfile(
                family="board-api",
                origins={"global": "https://boards-api.greenhouse.io/v1/boards"},
                path_template="/{tenant}/jobs",
            )
        },
        # Only the documented shared read host is profiled. EU-hosted board
        # pages (job-boards.eu.greenhouse.io) deliberately get NO host profile
        # until the region mapping is verified against the read API (M04B).
        regions=frozenset({"global"}),
        tenant_pattern=re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*"),
        id_pattern=re.compile(r"[0-9]+"),
        posting_hosts=(
            PostingHostProfile(
                vendor="greenhouse",
                host="boards.greenhouse.io",
                region="global",
                pattern=re.compile(
                    r"^https://boards\.greenhouse\.io/(?P<tenant>[A-Za-z0-9][A-Za-z0-9_-]*)"
                    r"/jobs/(?P<id>[0-9]+)$"
                ),
            ),
        ),
        adapter_kind=None,
    ),
    "lever": VendorProfile(
        name="lever",
        families={
            "postings-api": EndpointProfile(
                family="postings-api",
                origins={
                    "global": "https://api.lever.co/v0/postings",
                    "eu": "https://api.eu.lever.co/v0/postings",
                },
                path_template="/{tenant}",
            )
        },
        # The public posting hosts map to their documented data plane:
        # jobs.lever.co = global, jobs.eu.lever.co = EU (M04 ATS evidence).
        regions=frozenset({"global", "eu"}),
        tenant_pattern=re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*"),
        # M04B1: tightened to the verified identifier format — every `id`
        # observed on the live global and EU APIs (bounded probes
        # 2026-12-04) is a lowercase UUID, so the whole ID segment must be a
        # strict 8-4-4-4-12 hex UUID (not any 36 dash/hex characters).
        id_pattern=re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"),
        posting_hosts=(
            PostingHostProfile(
                vendor="lever",
                host="jobs.lever.co",
                region="global",
                # The evidenced /apply route (live applyUrl = hostedUrl +
                # "/apply", verified 2026-12-04) canonicalizes to the posting.
                pattern=re.compile(
                    r"^https://jobs\.lever\.co/(?P<tenant>[A-Za-z0-9][A-Za-z0-9_-]*)"
                    r"/(?P<id>[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
                    r"(?:/apply)?$"
                ),
            ),
            PostingHostProfile(
                vendor="lever",
                host="jobs.eu.lever.co",
                region="eu",
                pattern=re.compile(
                    r"^https://jobs\.eu\.lever\.co/(?P<tenant>[A-Za-z0-9][A-Za-z0-9_-]*)"
                    r"/(?P<id>[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
                    r"(?:/apply)?$"
                ),
            ),
        ),
        adapter_kind="lever",
    ),
}

# Vendor prefixes used ONLY for the populated-catalog diagnostic in the
# migration (never for binding or identity inference at runtime).
BOARD_VENDOR_PREFIXES = tuple(f"{name}-" for name in VENDOR_PROFILES)

# Provider adapter kinds that are board-scoped ATS kinds: a source of such a
# kind MUST have its namespace registered as a board (registry routing).
ADAPTER_KIND_VENDORS: Mapping[str, str] = {
    profile.adapter_kind: vendor
    for vendor, profile in VENDOR_PROFILES.items()
    if profile.adapter_kind is not None
}


def ats_host_profiles() -> tuple[PostingHostProfile, ...]:
    """All typed ATS posting-host profiles across registered vendors."""
    return tuple(p for profile in VENDOR_PROFILES.values() for p in profile.posting_hosts)


def parse_posting_url(profile: PostingHostProfile, url: str) -> tuple[str, str] | None:
    """Parse one typed ATS posting URL strictly. Returns (tenant, id) when the
    URL is an allowed HTTPS posting route on the profile's exact host; the
    query string (tracking parameters) is permitted and canonicalized away.
    Rejects: non-https, credentials, any port, subdomain/foreign hosts, extra
    path segments, trailing slash, and IDs outside the profile pattern.
    """
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme != "https":
        return None
    if parts.username is not None or parts.password is not None:
        return None
    try:
        if parts.port is not None:
            return None
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if host != profile.host:
        return None
    candidate = f"https://{host}{parts.path}"
    matched = profile.pattern.match(candidate)
    if matched is None:
        return None
    return matched.group("tenant"), matched.group("id")


# ---------------------------------------------------------------------------
# Registry entries
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class EvidenceEntry:
    date: str  # ISO YYYY-MM-DD, validated
    kind: str
    ref: str


@dataclass(frozen=True)
class EmployerEntry:
    key: str
    display_name: str
    aliases: tuple[str, ...]
    evidence: tuple[EvidenceEntry, ...]


@dataclass(frozen=True)
class BoardEntry:
    namespace: str
    employer: str
    vendor: str
    endpoint_family: str
    region: str
    tenant: str
    site_selector: str
    state: str
    snapshot_capable: bool
    board_brand: str | None
    display_url: str | None
    evidence: tuple[EvidenceEntry, ...]

    def tuple(self) -> tuple[str, str, str, str, str]:
        """The board identity tuple: unique in both directions (ADR 0006)."""
        return (self.vendor, self.endpoint_family, self.region, self.tenant, self.site_selector)


@dataclass(frozen=True)
class BoardRef:
    """Planner/persistence-facing view of one board binding."""

    namespace: str
    employer_key: str
    vendor: str
    endpoint_family: str
    region: str
    tenant: str
    site_selector: str = ""

    def tuple(self) -> tuple[str, str, str, str, str]:
        return (self.vendor, self.endpoint_family, self.region, self.tenant, self.site_selector)

    @classmethod
    def from_entry(cls, entry: BoardEntry) -> BoardRef:
        return cls(
            namespace=entry.namespace,
            employer_key=entry.employer,
            vendor=entry.vendor,
            endpoint_family=entry.endpoint_family,
            region=entry.region,
            tenant=entry.tenant,
            site_selector=entry.site_selector,
        )


@dataclass(frozen=True)
class BoardRegistry:
    employers: Mapping[str, EmployerEntry]
    boards: Mapping[str, BoardEntry]  # namespace -> entry
    # (vendor, region, tenant) -> namespace; validated unique (reverse mapping).
    board_index: Mapping[tuple[str, str, str], str]

    def board_refs(self) -> dict[str, BoardRef]:
        return {ns: BoardRef.from_entry(b) for ns, b in self.boards.items()}

    def public_payload(self, entry: BoardEntry) -> dict[str, object]:
        """Public, non-secret board metadata persisted with the binding.

        Never vacancy URLs, posting IDs or raw provider content (ADR 0006).
        """
        return {
            "employer_key": entry.employer,
            "vendor": entry.vendor,
            "endpoint_family": entry.endpoint_family,
            "region": entry.region,
            "tenant": entry.tenant,
            "site_selector": entry.site_selector,
            "state": entry.state,
            "snapshot_capable": entry.snapshot_capable,
            "board_brand": entry.board_brand,
            "display_url": entry.display_url,
        }


# Explicit allowlist of the two known live namespaces for the deterministic
# migration defaults (ADR 0006 compatibility clause). No key-prefix parsing:
# these are full reviewed bindings, hardcoded once.
KNOWN_LEGACY_BINDINGS: tuple[BoardEntry, ...] = (
    BoardEntry(
        namespace="ashby-teton",
        employer="teton-ai",
        vendor="ashby",
        endpoint_family="posting-api",
        region="global",
        tenant="teton",
        site_selector="",
        state="enabled",
        snapshot_capable=True,
        board_brand="Teton AI careers",
        display_url="https://jobs.ashbyhq.com/teton",
        evidence=(
            EvidenceEntry(
                date="2026-12-02",
                kind="employer-careers-links-board",
                ref="https://www.teton.ai/company/career (M02A verification, docs/SOURCES.md)",
            ),
            EvidenceEntry(
                date="2026-12-03",
                kind="endpoint-docs",
                ref="https://developers.ashbyhq.com/docs/public-job-posting-api",
            ),
        ),
    ),
    BoardEntry(
        namespace="ashby-pandektes",
        employer="pandektes",
        vendor="ashby",
        endpoint_family="posting-api",
        region="global",
        tenant="pandektes",
        site_selector="",
        state="enabled",
        snapshot_capable=True,
        board_brand="Pandektes careers",
        display_url="https://jobs.ashbyhq.com/pandektes",
        evidence=(
            EvidenceEntry(
                date="2026-12-02",
                kind="employer-careers-embeds-board",
                ref="https://pandektes.com/careers (M02A verification, docs/SOURCES.md)",
            ),
            EvidenceEntry(
                date="2026-12-03",
                kind="endpoint-docs",
                ref="https://developers.ashbyhq.com/docs/public-job-posting-api",
            ),
        ),
    ),
)


def _parse_evidence(raw: object, what: str) -> tuple[EvidenceEntry, ...]:
    if not isinstance(raw, list) or not raw:
        raise ValueError(f"{what} requires a non-empty 'evidence' list of dated entries")
    entries: list[EvidenceEntry] = []
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError(f"{what}.evidence entries must be tables")
        date_raw, kind, ref = item.get("date"), item.get("kind"), item.get("ref")
        if not isinstance(date_raw, str) or not _DATE_RE.match(date_raw):
            raise ValueError(f"{what}.evidence date must be an ISO YYYY-MM-DD string")
        try:
            date.fromisoformat(date_raw)
        except ValueError as exc:
            raise ValueError(f"{what}.evidence date {date_raw!r} is not a real date") from exc
        if not isinstance(kind, str) or not kind.strip():
            raise ValueError(f"{what}.evidence kind must be a non-empty string")
        if not isinstance(ref, str) or not ref.strip():
            raise ValueError(f"{what}.evidence ref must be a non-empty string")
        entries.append(EvidenceEntry(date=date_raw, kind=kind.strip(), ref=ref.strip()))
    return tuple(entries)


def _parse_employers(raw: object) -> dict[str, EmployerEntry]:
    if raw is None:
        return {}
    if not isinstance(raw, list) or not all(isinstance(e, dict) for e in raw):
        raise ValueError("employers must be a list of tables ([[employers]])")
    employers: dict[str, EmployerEntry] = {}
    for entry in raw:
        key = entry.get("key")
        if not isinstance(key, str) or not _KEY_RE.match(key):
            raise ValueError(
                "each [[employers]] entry needs a stable 'key' matching ^[a-z0-9][a-z0-9-]{0,49}$"
            )
        if key in employers:
            raise ValueError(f"duplicate employer key {key!r}")
        display = entry.get("display_name")
        if not isinstance(display, str) or not display.strip():
            raise ValueError(f"employers.{key}.display_name must be a non-empty string")
        aliases_raw = entry.get("aliases", [])
        if not isinstance(aliases_raw, list) or not all(
            isinstance(a, str) and a.strip() for a in aliases_raw
        ):
            raise ValueError(f"employers.{key}.aliases must be a list of non-empty strings")
        evidence = _parse_evidence(entry.get("evidence"), f"employers.{key}")
        employers[key] = EmployerEntry(
            key=key,
            display_name=display.strip(),
            aliases=tuple(a.strip() for a in aliases_raw),
            evidence=evidence,
        )
    return employers


def _parse_boards(raw: object, employers: Mapping[str, EmployerEntry]) -> BoardRegistry:
    if raw is None:
        raw = []
    if not isinstance(raw, list) or not all(isinstance(b, dict) for b in raw):
        raise ValueError("boards must be a list of tables ([[boards]])")
    boards: dict[str, BoardEntry] = {}
    tuples: dict[tuple[str, str, str, str, str], str] = {}
    reverse: dict[tuple[str, str, str], str] = {}
    for entry in raw:
        ns = entry.get("namespace")
        if not isinstance(ns, str) or not _KEY_RE.match(ns):
            raise ValueError(
                "each [[boards]] entry needs a 'namespace' matching ^[a-z0-9][a-z0-9-]{0,49}$ "
                "(the unique RoleRadar source namespace)"
            )
        if ns in boards:
            raise ValueError(f"duplicate board namespace {ns!r}")
        employer = entry.get("employer")
        if not isinstance(employer, str) or employer not in employers:
            raise ValueError(f"boards.{ns}.employer must reference a registered [[employers]] key")
        vendor = entry.get("vendor")
        if not isinstance(vendor, str) or vendor not in VENDOR_PROFILES:
            raise ValueError(
                f"boards.{ns}.vendor must be one of {sorted(VENDOR_PROFILES)} (got {vendor!r})"
            )
        profile = VENDOR_PROFILES[vendor]
        family = entry.get("endpoint_family")
        if not isinstance(family, str) or family not in profile.families:
            raise ValueError(
                f"boards.{ns}.endpoint_family must be one of "
                f"{sorted(profile.families)} for vendor {vendor!r} (got {family!r})"
            )
        region = entry.get("region")
        if not isinstance(region, str) or region not in profile.regions:
            raise ValueError(
                f"boards.{ns}.region must be one of {sorted(profile.regions)} for vendor "
                f"{vendor!r} (got {region!r})"
            )
        tenant = entry.get("tenant")
        if (
            not isinstance(tenant, str)
            or not tenant
            or profile.tenant_pattern.fullmatch(tenant) is None
        ):
            raise ValueError(
                f"boards.{ns}.tenant {tenant!r} fails the {vendor!r} dataset-selector "
                "character/case validation from official evidence"
            )
        site = entry.get("site_selector", "")
        if site is None:
            site = ""
        if not isinstance(site, str) or (site and profile.tenant_pattern.fullmatch(site) is None):
            raise ValueError(f"boards.{ns}.site_selector is not a valid selector token")
        state = entry.get("state")
        if not isinstance(state, str) or state not in BOARD_STATES:
            raise ValueError(
                f"boards.{ns}.state must be one of {sorted(BOARD_STATES)} (got {state!r})"
            )
        snapshot = entry.get("snapshot_capable", False)
        if not isinstance(snapshot, bool):
            raise ValueError(f"boards.{ns}.snapshot_capable must be a boolean")
        brand = entry.get("board_brand")
        if brand is not None and (not isinstance(brand, str) or not brand.strip()):
            raise ValueError(f"boards.{ns}.board_brand must be a non-empty string or absent")
        display_url = entry.get("display_url")
        if display_url is not None and (
            not isinstance(display_url, str) or not display_url.startswith("https://")
        ):
            raise ValueError(f"boards.{ns}.display_url must be an https URL or absent")
        evidence = _parse_evidence(entry.get("evidence"), f"boards.{ns}")
        board = BoardEntry(
            namespace=ns,
            employer=employer,
            vendor=vendor,
            endpoint_family=family,
            region=region,
            tenant=tenant,
            site_selector=site,
            state=state,
            snapshot_capable=snapshot,
            board_brand=brand.strip() if isinstance(brand, str) else None,
            display_url=display_url,
            evidence=evidence,
        )
        tup = board.tuple()
        if tup in tuples:
            raise ValueError(
                f"duplicate board identity (vendor, endpoint_family, region, tenant, "
                f"site_selector) {tup}: namespaces {tuples[tup]!r} and {ns!r}"
            )
        tuples[tup] = ns
        rev = (vendor, region, tenant)
        if rev in reverse and reverse[rev] != ns:
            raise ValueError(
                f"conflicting reverse mapping {rev}: namespaces {reverse[rev]!r} and {ns!r} "
                "(the same vendor/region/tenant must resolve to exactly one namespace)"
            )
        reverse[rev] = ns
        # A vendor without an adapter can never be enabled.
        if profile.adapter_kind is None and state == "enabled":
            raise ValueError(
                f"boards.{ns}: vendor {vendor!r} has no adapter yet; state must not be "
                "'enabled' until its adapter lands (M04B)"
            )
        boards[ns] = board
    return BoardRegistry(employers=employers, boards=boards, board_index=reverse)


def parse_registry(raw_employers: object, raw_boards: object) -> BoardRegistry:
    """Parse and fully validate the [[employers]] / [[boards]] config tables."""
    employers = _parse_employers(raw_employers)
    return _parse_boards(raw_boards, employers)


# ---------------------------------------------------------------------------
# Durable bindings (PostgreSQL) — sync, verify, persisted view
# ---------------------------------------------------------------------------


def populated_namespaces(session: Session) -> set[str]:
    """Namespaces that have collected data (occurrences, runs or coverage)."""
    names: set[str] = set()
    for column in (
        SourceOccurrence.source_key,
        IngestionRun.source_key,
        BoardCoverage.source_key,
    ):
        names.update(session.execute(select(column).distinct()).scalars().all())
    return names


def _row_tuple(row: BoardBinding) -> tuple[str, str, str, str, str]:
    return (row.vendor, row.endpoint_family, row.region, row.tenant, row.site_selector or "")


def _conflicts(
    session: Session, boards: Mapping[str, BoardRef], populated: set[str] | None = None
) -> list[tuple[str, tuple[str, ...] | None, tuple[str, ...]]]:
    """(namespace, stored tuple or None, configured tuple) for every populated
    namespace whose durable binding conflicts with the reviewed registry.

    `stored is None` means: the namespace already has collected data but NO
    durable board binding, and the reviewed registry now wants to create one.
    Creating a new ATS binding for an already-populated non-ATS namespace
    would reinterpret that historical data as another board's evidence, so it
    is a conflict too (M04B1 regression guard).
    """
    if populated is None:
        populated = populated_namespaces(session)
    existing = {row.namespace: row for row in session.execute(select(BoardBinding)).scalars()}
    conflicts: list[tuple[str, tuple[str, ...] | None, tuple[str, ...]]] = []
    for ns in sorted(boards):
        row = existing.get(ns)
        configured = boards[ns].tuple()
        if row is None:
            if ns in populated:
                conflicts.append((ns, None, configured))
            continue
        stored = _row_tuple(row)
        if stored != configured and (row.populated or ns in populated):
            conflicts.append((ns, stored, configured))
    return conflicts


def conflict_message(conflicts: list[tuple[str, tuple[str, ...] | None, tuple[str, ...]]]) -> str:
    lines = [
        "board binding conflict: a populated namespace's durable binding differs from the "
        "reviewed registry; refusing to run before any provider request or catalog mutation."
    ]
    for ns, stored, configured in conflicts:
        if stored is None:
            lines.append(
                f"  namespace {ns!r}: no durable board binding exists, but the namespace already "
                "has collected data; registering it as board (vendor, family, region, tenant, "
                f"site) = {configured} would reinterpret that historical data as another board's. "
                "Remove the collected data through the erasure path first, or choose a different "
                "namespace for the new board."
            )
            continue
        lines.append(
            f"  namespace {ns!r}: stored binding (vendor, family, region, tenant, site) = "
            f"{stored}; configured = {configured}. Restore the original binding in [[boards]] "
            "or retire the namespace explicitly; do not reassign collected data to another board."
        )
    return "\n".join(lines)


def source_binding_conflicts(
    session: Session, source_vendors: Mapping[str, str | None]
) -> list[tuple[str, tuple[str, ...], tuple[str, ...]]]:
    """(namespace, stored binding tuple, source vendor tuple) for every
    configured source whose namespace already carries a durable board
    binding for a DIFFERENT provider.

    This closes the replacement hole the registry-only check cannot see: a
    board removed from [[boards]] keeps its durable binding, so reusing that
    namespace for another provider kind (including a non-ATS source) would
    write unrelated provider data into collected evidence while the planner
    still resolves the namespace through its persisted ATS binding.
    """
    existing = {row.namespace: row for row in session.execute(select(BoardBinding)).scalars()}
    conflicts: list[tuple[str, tuple[str, ...], tuple[str, ...]]] = []
    for ns in sorted(source_vendors):
        row = existing.get(ns)
        if row is None:
            continue
        vendor = source_vendors[ns]
        if vendor != row.vendor:
            conflicts.append(
                (ns, _row_tuple(row), (vendor if vendor is not None else "<non-ATS>",))
            )
    return conflicts


def source_conflict_message(conflicts: list[tuple[str, tuple[str, ...], tuple[str, ...]]]) -> str:
    lines = [
        "source/board binding conflict: a configured source reuses a namespace that already "
        "has a durable board binding for another provider; refusing to run before any provider "
        "request or catalog mutation."
    ]
    for ns, stored, configured in conflicts:
        lines.append(
            f"  namespace {ns!r}: durable binding vendor={stored[0]!r} "
            f"(tenant={stored[3]!r}); the configured source provider serves {configured[0]!r}. "
            "Rename the source or restore the board in [[boards]]; do not write another "
            "provider's data into a bound namespace."
        )
    return "\n".join(lines)


def verify_board_bindings(
    session: Session,
    boards: Mapping[str, BoardRef],
    source_vendors: Mapping[str, str | None] | None = None,
) -> list[tuple[str, tuple[str, ...] | None, tuple[str, ...]]]:
    """Read-only conflict check (no writes). Returns the conflict list.

    With `source_vendors` (source key -> ATS vendor of its provider kind, or
    None for non-ATS sources), also validates configured source namespaces
    against durable bindings that are absent from the current registry.
    """
    conflicts: list[tuple[str, tuple[str, ...] | None, tuple[str, ...]]] = list(
        _conflicts(session, boards)
    )
    if source_vendors is not None:
        conflicts.extend(source_binding_conflicts(session, source_vendors))
    return conflicts


@dataclass(frozen=True)
class BindingSyncReport:
    created: tuple[str, ...] = ()
    updated: tuple[str, ...] = ()
    marked_populated: tuple[str, ...] = ()


def sync_board_bindings(
    session: Session,
    boards: Mapping[str, BoardRef],
    now: datetime,
    source_vendors: Mapping[str, str | None] | None = None,
) -> BindingSyncReport:
    """Validate-then-write sync of the reviewed registry into `board_bindings`.

    Runs under the writer lock before any provider request or catalog
    mutation. Bindings of POPULATED namespaces are immutable: a config edit
    that reassigns one raises BoardBindingConflictError before anything is
    written. Bindings of not-yet-populated namespaces may be re-bound until
    first acquisition. Bindings absent from the current config are preserved
    (removing a board's fetch config keeps its lawful evidence and removal
    obligations).

    With `source_vendors` (source key -> ATS vendor of its provider kind, or
    None for non-ATS sources), configured source namespaces are additionally
    validated against ALL durable bindings — including bindings whose board is
    no longer in the registry — so a replacement provider can never write into
    a bound namespace.
    """
    populated = populated_namespaces(session)
    conflicts = _conflicts(session, boards, populated)
    src_conflicts = (
        source_binding_conflicts(session, source_vendors) if source_vendors is not None else []
    )
    if conflicts or src_conflicts:
        parts = []
        if conflicts:
            parts.append(conflict_message(conflicts))
        if src_conflicts:
            parts.append(source_conflict_message(src_conflicts))
        raise BoardBindingConflictError("\n".join(parts))
    existing = {row.namespace: row for row in session.execute(select(BoardBinding)).scalars()}
    created: list[str] = []
    updated: list[str] = []
    marked: list[str] = []
    for ns in sorted(boards):
        ref = boards[ns]
        row = existing.get(ns)
        payload: dict[str, object] = {
            "employer_key": ref.employer_key,
            "vendor": ref.vendor,
            "endpoint_family": ref.endpoint_family,
            "region": ref.region,
            "tenant": ref.tenant,
            "site_selector": ref.site_selector,
        }
        if row is None:
            session.add(
                BoardBinding(
                    namespace=ns,
                    employer_key=ref.employer_key,
                    vendor=ref.vendor,
                    endpoint_family=ref.endpoint_family,
                    region=ref.region,
                    tenant=ref.tenant,
                    site_selector=ref.site_selector,
                    binding=payload,
                    rule_version=BINDING_RULE_VERSION,
                    populated=ns in populated,
                    bound_at=now,
                )
            )
            created.append(ns)
            continue
        if _row_tuple(row) != ref.tuple():
            # Not populated (checked above): rebinding is allowed before the
            # first acquisition.
            row.employer_key = ref.employer_key
            row.vendor = ref.vendor
            row.endpoint_family = ref.endpoint_family
            row.region = ref.region
            row.tenant = ref.tenant
            row.site_selector = ref.site_selector
            row.binding = payload
            row.rule_version = BINDING_RULE_VERSION
            row.bound_at = now
            updated.append(ns)
        if ns in populated and not row.populated:
            row.populated = True
            marked.append(ns)
    for ns, row in existing.items():
        if ns in populated and not row.populated and ns not in marked:
            row.populated = True
            marked.append(ns)
    session.flush()
    return BindingSyncReport(
        created=tuple(created), updated=tuple(updated), marked_populated=tuple(sorted(marked))
    )


def persisted_board_refs(session: Session) -> dict[str, BoardRef]:
    """Durable bindings as planner-facing refs (namespace -> BoardRef)."""
    return {
        row.namespace: BoardRef(
            namespace=row.namespace,
            employer_key=row.employer_key,
            vendor=row.vendor,
            endpoint_family=row.endpoint_family,
            region=row.region,
            tenant=row.tenant,
            site_selector=row.site_selector or "",
        )
        for row in session.execute(select(BoardBinding)).scalars()
    }


def merge_persisted_boards(
    mc_boards: Mapping[str, BoardRef], persisted: Mapping[str, BoardRef]
) -> tuple[dict[str, BoardRef], dict[tuple[str, str, str], str]]:
    """Merge persisted (durable, authoritative) bindings over the config view.

    Returns (boards, board_index) for the planner. A persisted binding always
    wins for its namespace, so pausing/removing a board from config never
    changes identity resolution of its collected data.
    """
    boards = dict(mc_boards)
    index: dict[tuple[str, str, str], str] = {}
    for ns, ref in mc_boards.items():
        index[(ref.vendor, ref.region, ref.tenant)] = ns
    for ns, ref in persisted.items():
        boards[ns] = ref
        index[(ref.vendor, ref.region, ref.tenant)] = ns
    return boards, index
