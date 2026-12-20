"""Configuration loading.

Settings come from a TOML file (`config.toml`, git-ignored, copied from
`config.example.toml`) plus environment overrides. Source scope parameters and
rate policy are data: they define a run, never an occurrence's identity.
"""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel

from roleradar.deployment import (
    DEPLOYMENT_LOCAL,
    PrivateDeployment,
    private_deployment,
)
from roleradar.registry import (
    ADAPTER_KIND_VENDORS,
    VENDOR_PROFILES,
    BoardRegistry,
    parse_registry,
)

if TYPE_CHECKING:
    from roleradar.catalog.planner import MatchingConfig
    from roleradar.catalog.ranking import PreferenceProfile

DEFAULT_CONFIG_NAME = "config.toml"
EXAMPLE_CONFIG_NAME = "config.example.toml"
ENV_CONFIG = "ROLERADAR_CONFIG"
ENV_DATABASE_URL = "ROLERADAR_DATABASE_URL"

_KEY_RE_LOCAL = re.compile(r"^[a-z0-9][a-z0-9-]{0,49}$")


class HttpBudgets(BaseModel):
    connect_timeout_seconds: float = 5.0
    read_timeout_seconds: float = 15.0
    attempts_per_page: int = 3
    run_budget_seconds: float = 90.0


class ApiSettings(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8000
    # M09A.1 (ADR 0009): deployment mode. Omission selects `local`.
    # `tailscale-serve` is the explicit private mode with exactly one
    # canonical HTTPS origin (`private_origin`) and one Serve-asserted owner
    # login (`tailscale_owner_login`); both are validated at startup
    # (roleradar.deployment.private_deployment) and rejected in local mode.
    deployment_mode: str = DEPLOYMENT_LOCAL
    private_origin: str | None = None
    tailscale_owner_login: str | None = None
    # M09C (ADR 0009 follow-up): optional private read-boundary exclusions —
    # deployment-specific source namespaces withheld from the private read
    # boundary (validated in load_config; kept out of Git, placeholders only
    # in tracked examples). Valid only with `tailscale-serve`.
    private_excluded_namespaces: list[str] | None = None


# Initial Copenhagen-area workplace definition for the read-side local feed
# (PRODUCT.md: editable municipality list, independent of acquisition filters).
# Matching (M05A, roleradar.catalog.workplace.place_verdict) compares whole
# place components against a configured entry or an explicitly supported
# spelling on token edges after case/Unicode/delimiter normalization — never a
# raw substring, so "Lyngbyvej 20, Aarhus" or "New Copenhagen, Alaska" do not
# match. Both English and Danish spellings are listed. "Denmark" is
# deliberately NOT an area entry: the local view is the Copenhagen area, not
# the whole country.
DEFAULT_AREA_MUNICIPALITIES: tuple[str, ...] = (
    "Copenhagen",
    "København",
    "Frederiksberg",
    "Gentofte",
    "Gladsaxe",
    "Lyngby-Taarbæk",
    "Lyngby",
    "Tårnby",
    "Dragør",
    "Hvidovre",
    "Brøndby",
    "Vallensbæk",
    "Ishøj",
    "Albertslund",
    "Ballerup",
    "Herlev",
    "Rødovre",
    "Glostrup",
    "Høje-Taastrup",
    "Rudersdal",
    "Furesø",
    "Egedal",
)


class AreaSettings(BaseModel):
    """Workplace-area definition used by the local read view only."""

    municipalities: list[str] = list(DEFAULT_AREA_MUNICIPALITIES)


class DatabaseSettings(BaseModel):
    url: str = "postgresql+psycopg://roleradar:roleradar@127.0.0.1:5432/roleradar"


# Listing URLs may drive an automatic cross-source merge ONLY when they match
# one of these host-anchored, posting-id-bearing patterns (ADR 0003) AND the
# host is not a configured provider's own host: a generic careers page or a
# shared application landing page does not uniquely identify an employer
# requisition. Patterns are matched from the start of the URL (`re.match`).
#
# M04A audit (ADR 0006): ATS posting hosts (jobs.ashbyhq.com,
# boards.greenhouse.io, jobs.lever.co / jobs.eu.lever.co) are REMOVED from
# this fallback. With the stock pre-M04A config, jobs.ashbyhq.com was already
# excluded because it is a configured provider host (site_url), but the
# Greenhouse/Lever posting hosts were not, so a listing URL on those hosts
# could previously match without any registry check. ATS hosts are now
# handled ONLY by the typed vendor posting-host profiles derived from the
# [[boards]] registry (roleradar.registry), and the planner never applies the
# generic fallback on an ATS posting host — a generic pattern cannot evade
# the registry mapping. Add a non-ATS employer posting-level pattern here only
# after review.
DEFAULT_CANONICAL_URL_PATTERNS: tuple[str, ...] = ()

# Explicit per-aggregator per-vendor upstream-claim decoders (ADR 0006). An
# aggregator's upstream `source`/`external_id` claim becomes identity evidence
# ONLY through a decoder listed here AND a unique registered board resolution;
# anything else stays inspection evidence. The Freehire→Ashby `tenant:UUID`
# contract is the one verified in M02C. Greenhouse/Lever upstream claims have
# no decoder and stay inert: Lever has no independently verified aggregator
# contract with regional evidence, and a regionless claim never resolves for a
# multi-region vendor (M04B1).
DEFAULT_UPSTREAM_CLAIMS: tuple[dict[str, str], ...] = (
    {"aggregator": "freehire", "vendor": "ashby", "format": "tenant:id"},
)


class UpstreamClaim(BaseModel):
    """One explicit upstream-claim decoder: aggregator source + ATS vendor."""

    aggregator: str
    vendor: str
    format: str = "tenant:id"


class MatchingSettings(BaseModel):
    """Deterministic cross-source identity evidence settings (ADR 0002/0003/0004/0006)."""

    canonical_url_patterns: list[str] = list(DEFAULT_CANONICAL_URL_PATTERNS)
    upstream_claims: list[UpstreamClaim] = [
        UpstreamClaim(**claim) for claim in DEFAULT_UPSTREAM_CLAIMS
    ]


# --- M03B availability defaults (ADR 0005) ---------------------------------
# Freshness limits are configurable per source under
# [sources.<key>.availability]; these are the global defaults. Observation age
# limit starts at seven days; the direct-status verification age limit at 24
# hours; a status response clearly older than the freshness budget at receipt
# (initially one hour) is rejected as stale evidence. M03C: confirmed
# canonical closure no longer ages out, so there is no closure_max_age setting.
DEFAULT_OBSERVATION_MAX_AGE_SECONDS = 7 * 86400.0
DEFAULT_VERIFICATION_MAX_AGE_SECONDS = 86400.0
DEFAULT_STATUS_FRESHNESS_BUDGET_SECONDS = 3600.0


class AvailabilityDefaults(BaseModel):
    """Global availability defaults (ADR 0005); per-source tables override."""

    observation_max_age_seconds: float = DEFAULT_OBSERVATION_MAX_AGE_SECONDS
    verification_max_age_seconds: float = DEFAULT_VERIFICATION_MAX_AGE_SECONDS
    status_freshness_budget_seconds: float = DEFAULT_STATUS_FRESHNESS_BUDGET_SECONDS


@dataclass(frozen=True)
class AvailabilitySettings:
    """Per-source availability/lifecycle settings (merged over the defaults)."""

    observation_max_age_seconds: float = DEFAULT_OBSERVATION_MAX_AGE_SECONDS
    verification_max_age_seconds: float = DEFAULT_VERIFICATION_MAX_AGE_SECONDS
    status_freshness_budget_seconds: float = DEFAULT_STATUS_FRESHNESS_BUDGET_SECONDS
    # Whether this source has an applicable direct-status recheck route (e.g.
    # Jobicy's batch status API). Status checks only ever run inside the
    # source's own eligible pass — never a separate poller.
    has_status_route: bool = False
    # Batch shape for the status route: at most this many IDs per request and
    # at most this many batches per run (0 disables the status phase).
    status_batch_size: int = 100
    status_max_batches_per_run: int = 0


class RequestGroup(BaseModel):
    """One shared provider/host request-limit group (M03B operations).

    Every outgoing request to a member host is recorded in the request ledger
    under this group IN ADDITION to its source scope, so a shared quota (e.g.
    Jobicy's feed + status endpoints, or several Ashby tenants on one posting
    API host) is enforced across sources and invocations. Hosts must be
    disjoint across groups. Source run cadence stays independent.
    """

    name: str
    hosts: list[str]
    max_requests_in_window: int = 0
    request_window_seconds: float = 60.0
    min_request_interval_seconds: float = 0.0


# --- M06A deterministic relevance (private preference profile) --------------
# The owner's preference profile lives in a SEPARATE git-ignored TOML file
# (default `profile.toml` next to the config file; see profile.example.toml).
# It is preference context only — never committed, never hardcoded, never
# exposed through public fixtures. A missing file means the neutral default
# profile (every dimension value equally accepted); an invalid file is a
# config error, like any other malformed setting.
DEFAULT_PROFILE_NAME = "profile.toml"


@dataclass(frozen=True)
class RankingSettings:
    """M06A read-time relevance settings: where the private profile lives and
    the loaded profile itself (or the neutral default when no file exists).

    The profile type is imported lazily (TYPE_CHECKING only) because
    roleradar.catalog pulls in the planner, which imports this module.
    """

    profile_path: str | None = DEFAULT_PROFILE_NAME
    profile: PreferenceProfile = field(default_factory=lambda: _neutral_ranking_profile())
    profile_source: str = "default"  # "default" or "file"


def _neutral_ranking_profile() -> PreferenceProfile:
    from roleradar.catalog.ranking import neutral_profile

    return neutral_profile()


class LiveLookupSettings(BaseModel):
    """Mode-C live lookup allowlists (ADR 0007 C; M04E brief + M04F brief).

    A dedicated, reviewed allowlist DISTINCT from `enabled`: only sources
    listed in `allow` may be dispatched by the explicit user-initiated
    loopback board-lookup action (`POST /live/lookup`), and only sources in
    `search_allow` by the source-specific search action (`POST /live/search`,
    M04F Careers Denmark). `enabled = false` keeps preventing
    `ingest`/scheduler requests entirely; allowlisting a source never enables
    ingestion for it, and an unapproved source (e.g. SEB) is rejected before
    any network dispatch. Each `allow` key must be a configured source whose
    namespace is a registered [[boards]] entry of a board-scoped ATS vendor
    with an adapter, and whose board state is not blocked/retired. Each
    `search_allow` key must be a configured MCP search source whose base_url
    is EXACTLY the server-approved pinned endpoint (validated at config load).
    """

    allow: list[str] = []
    # M04F: reviewed search sources for `POST /live/search` (source-specific
    # search action beside the board action). Keep distinct from `enabled`.
    search_allow: list[str] = []
    # Hard end-to-end cap for one dispatched lookup click (the M04E brief's
    # 10-second pilot default).
    dispatch_timeout_seconds: float = 10.0
    # One list-page attempt per click, at most this many rows (the adapter's
    # own page cap still applies).
    page_limit: int = 100
    # M04F search bounds: rows per search page (provider cap is 25/call), max
    # logical pages per action, max rows per action.
    search_page_rows: int = 10
    search_max_pages: int = 2
    search_max_rows: int = 20
    # M04F review fix: directory for fail-closed embargo recovery markers
    # (scope key + absolute expiry only), written when an embargo's database
    # write fails so an app restart cannot reopen the embargo. A relative
    # path resolves against the config file's directory. Optional.
    embargo_marker_dir: str | None = None


# Provider kinds whose documented fair use allows at most one automated pass
# per hour across ALL configured instances (Jobicy). Configuring more than
# one ENABLED instance of such a kind is rejected; use named scopes on the
# single instance instead.
PASS_LIMITED_KINDS = frozenset({"jobicy"})


@dataclass(frozen=True)
class RetentionPolicy:
    """Per-source retention/removal rules (docs/SOURCES.md register).

    `remove_expired` deletes the source's stored occurrences whose
    provider-stated expiry has elapsed (provider-content removal, never
    canonical closure). Sources whose retention requirement is removal on
    confirmed closure only keep their rows until that signal exists (M03).
    """

    remove_expired: bool = False


@dataclass(frozen=True)
class SourceConfig:
    """One provider source: access, policy, and the named discovery scopes.

    `scope` is the legacy default scope; `scopes` holds named scopes. Limits
    are per source, never per scope: `min_request_interval_seconds` paces
    requests within a pass and `min_run_interval_seconds` paces whole runs
    across all scopes (e.g. Jobicy's one automated pass per hour).
    """

    source_key: str
    enabled: bool
    base_url: str
    page_size: int
    display_name: str
    site_url: str
    scope: dict[str, str] = field(default_factory=dict)
    # RoleRadar's own minimum delay between requests within one pass. Providers
    # may be stricter; the stricter value wins.
    min_request_interval_seconds: float = 0.0
    # Adapter kind for the provider registry; defaults to the source key.
    kind: str | None = None
    # Minimum seconds between two runs of this source across ALL scopes.
    # 0 disables the guard.
    min_run_interval_seconds: float = 0.0
    # Named scopes: [sources.<key>.scopes.<name>] tables.
    scopes: dict[str, dict[str, str]] = field(default_factory=dict)
    # Adapter-specific settings: [sources.<key>.adapter] table.
    adapter: dict[str, str] = field(default_factory=dict)
    # Field-resolution authority tier for this source (lower = more
    # authoritative employer evidence; default 1 = aggregator). Employer ATS
    # boards (e.g. Ashby) should use 0.
    authority_tier: int = 1
    # Per-source retention/removal policy: [sources.<key>.retention] table.
    retention: RetentionPolicy = field(default_factory=RetentionPolicy)
    # Whether this source's occurrences may join AUTOMATIC cross-source
    # matching (ADR 0004). Required-erasure sources without a permitted durable
    # matching key (e.g. Himalayas, whose external ID is a URL that must be
    # erased) set auto_match = false: ordinary acquisition, same-source
    # deduplication and retention are unaffected.
    auto_match: bool = True
    # Cross-invocation request limit: at most `max_requests_in_window` requests
    # per `request_window_seconds` rolling window for this source, enforced
    # across separate ingestion invocations via the persistent request ledger
    # (0 disables the window cap). Source level, never per scope.
    max_requests_in_window: int = 0
    request_window_seconds: float = 60.0
    # M03B: per-source availability/lifecycle settings ([sources.<key>.availability]).
    availability: AvailabilitySettings = field(default_factory=AvailabilitySettings)
    # M03B: wall-clock minute to avoid for this source's runs where a
    # wall-clock schedule is configured (e.g. Jobicy asks for passes away from
    # minute 00). A run starting in that minute is skipped with zero requests.
    avoid_minute: int | None = None

    @property
    def provider_kind(self) -> str:
        return self.kind or self.source_key

    def all_scopes(self) -> dict[str, dict[str, str]]:
        merged: dict[str, dict[str, str]] = {
            name: dict(params) for name, params in self.scopes.items()
        }
        if self.scope:
            merged.setdefault("default", dict(self.scope))
        elif not merged:
            merged["default"] = {}
        return merged

    def scope_params(self, name: str = "default") -> dict[str, str]:
        scopes = self.all_scopes()
        if name not in scopes:
            available = ", ".join(sorted(scopes))
            raise KeyError(
                f"unknown scope {name!r} for source {self.source_key!r}; available: {available}"
            )
        return dict(scopes[name])


@dataclass(frozen=True)
class Config:
    database: DatabaseSettings
    api: ApiSettings
    http: HttpBudgets
    area: AreaSettings
    matching: MatchingSettings
    sources: dict[str, SourceConfig]
    # M04A: typed employer/board registry (ADR 0006). Board namespaces resolve
    # adapter endpoints, catalog identity and policy references through this.
    registry: BoardRegistry = field(default_factory=lambda: parse_registry(None, None))
    # M03B: global availability defaults + shared provider/host request groups.
    availability: AvailabilityDefaults = field(default_factory=AvailabilityDefaults)
    request_groups: tuple[RequestGroup, ...] = ()
    # M04E: reviewed mode-C live lookup allowlist (ADR 0007 C). Independent of
    # per-source `enabled` (which keeps gating ingest/scheduler requests).
    live_lookup: LiveLookupSettings = field(default_factory=LiveLookupSettings)
    # M06A: deterministic read-time relevance settings + private profile.
    ranking: RankingSettings = field(default_factory=RankingSettings)
    # M09A.1 (ADR 0009): the validated private deployment, or None in local
    # mode (the default). Validated at load; see roleradar.deployment.
    deployment: PrivateDeployment | None = None
    # M09C (ADR 0009 follow-up): validated private read-boundary exclusions
    # (deployment-specific namespaces, external to Git), or None. Only set in
    # `tailscale-serve` mode; see _check_private_exclusions.
    private_excluded_namespaces: frozenset[str] | None = None

    def source(self, source_key: str) -> SourceConfig:
        try:
            return self.sources[source_key]
        except KeyError:
            raise KeyError(f"unknown source: {source_key!r}") from None

    def groups_for_host(self, host: str | None) -> tuple[RequestGroup, ...]:
        """Request groups whose member hosts include `host` (normalized)."""
        if not host:
            return ()
        wanted = host.lower()
        return tuple(g for g in self.request_groups if wanted in {h.lower() for h in g.hosts})

    def availability_for(self, source_key: str) -> AvailabilitySettings:
        """Merged availability settings for one source (per-source over defaults)."""
        base = self.availability
        src = self.sources.get(source_key)
        if src is None:
            return AvailabilitySettings(
                observation_max_age_seconds=base.observation_max_age_seconds,
                verification_max_age_seconds=base.verification_max_age_seconds,
                status_freshness_budget_seconds=base.status_freshness_budget_seconds,
            )
        av = src.availability
        return AvailabilitySettings(
            observation_max_age_seconds=av.observation_max_age_seconds,
            verification_max_age_seconds=av.verification_max_age_seconds,
            status_freshness_budget_seconds=av.status_freshness_budget_seconds,
            has_status_route=av.has_status_route,
            status_batch_size=av.status_batch_size,
            status_max_batches_per_run=av.status_max_batches_per_run,
        )


def _get_str(table: dict[str, object], key: str, default: str) -> str:
    value = table.get(key, default)
    if not isinstance(value, str):
        raise ValueError(f"{key} must be a string")
    return value


def _get_int(table: dict[str, object], key: str, default: int) -> int:
    value = table.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{key} must be an integer")
    return value


def _get_float(table: dict[str, object], key: str, default: float) -> float:
    value = table.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{key} must be a number")
    return float(value)


def _get_bool(table: dict[str, object], key: str, default: bool) -> bool:
    value = table.get(key, default)
    if not isinstance(value, bool):
        raise ValueError(f"{key} must be a boolean")
    return value


def _get_str_or_none(table: dict[str, object], key: str) -> str | None:
    value = table.get(key)
    if value is not None and not isinstance(value, str):
        raise ValueError(f"{key} must be a string")
    return value


def _str_table(raw: object, what: str) -> dict[str, str]:
    if not isinstance(raw, dict):
        raise ValueError(f"{what} must be a table")
    return {str(k): str(v) for k, v in raw.items()}


def _availability_settings(
    table: dict[str, object], what: str, defaults: AvailabilityDefaults | None = None
) -> AvailabilitySettings:
    base = defaults or AvailabilityDefaults()

    def _num(key: str, default: float) -> float:
        value = table.get(key, default)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"{what}.{key} must be a number")
        if float(value) <= 0:
            raise ValueError(f"{what}.{key} must be > 0")
        return float(value)

    def _int(key: str, default: int, minimum: int) -> int:
        value = table.get(key, default)
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"{what}.{key} must be an integer")
        if value < minimum:
            raise ValueError(f"{what}.{key} must be >= {minimum}")
        return value

    batch_size = _int("status_batch_size", 100, 1)
    if batch_size > 100:
        # Jobicy's batch status route accepts at most 100 IDs per request.
        raise ValueError(f"{what}.status_batch_size must be <= 100")
    return AvailabilitySettings(
        observation_max_age_seconds=_num(
            "observation_max_age_seconds", base.observation_max_age_seconds
        ),
        verification_max_age_seconds=_num(
            "verification_max_age_seconds", base.verification_max_age_seconds
        ),
        status_freshness_budget_seconds=_num(
            "status_freshness_budget_seconds", base.status_freshness_budget_seconds
        ),
        has_status_route=_get_bool(table, "has_status_route", False),
        status_batch_size=batch_size,
        status_max_batches_per_run=_int("status_max_batches_per_run", 0, 0),
    )


def _source_config(
    source_key: str,
    raw: dict[str, object],
    availability_defaults: AvailabilityDefaults | None = None,
) -> SourceConfig:
    if not isinstance(raw, dict):
        raise ValueError(f"[sources.{source_key}] must be a table")
    scope = _str_table(raw.get("scope", {}), f"sources.{source_key}.scope")
    scopes_raw = raw.get("scopes", {})
    if not isinstance(scopes_raw, dict):
        raise ValueError(f"sources.{source_key}.scopes must be a table of tables")
    scopes = {
        str(name): _str_table(table, f"sources.{source_key}.scopes.{name}")
        for name, table in scopes_raw.items()
    }
    adapter = _str_table(raw.get("adapter", {}), f"sources.{source_key}.adapter")
    retention_raw = raw.get("retention", {})
    if not isinstance(retention_raw, dict):
        raise ValueError(f"sources.{source_key}.retention must be a table")
    retention = RetentionPolicy(remove_expired=_get_bool(retention_raw, "remove_expired", False))
    availability_raw = raw.get("availability", {})
    if not isinstance(availability_raw, dict):
        raise ValueError(f"sources.{source_key}.availability must be a table")
    availability = _availability_settings(
        availability_raw, f"sources.{source_key}.availability", availability_defaults
    )
    avoid_minute_raw = raw.get("avoid_minute")
    avoid_minute: int | None = None
    if avoid_minute_raw is not None:
        if isinstance(avoid_minute_raw, bool) or not isinstance(avoid_minute_raw, int):
            raise ValueError(f"sources.{source_key}.avoid_minute must be an integer 0-59")
        if not 0 <= avoid_minute_raw <= 59:
            raise ValueError(f"sources.{source_key}.avoid_minute must be an integer 0-59")
        avoid_minute = avoid_minute_raw
    kind_raw = raw.get("kind")
    if kind_raw is not None and not isinstance(kind_raw, str):
        raise ValueError(f"sources.{source_key}.kind must be a string")
    page_size = _get_int(raw, "page_size", 5)
    if not 1 <= page_size <= 100:
        raise ValueError(f"sources.{source_key}.page_size must be between 1 and 100")
    authority_tier = _get_int(raw, "authority_tier", 1)
    if not 0 <= authority_tier <= 9:
        raise ValueError(f"sources.{source_key}.authority_tier must be between 0 and 9")
    max_requests_in_window = _get_int(raw, "max_requests_in_window", 0)
    if max_requests_in_window < 0:
        raise ValueError(f"sources.{source_key}.max_requests_in_window must be >= 0")
    request_window_seconds = _get_float(raw, "request_window_seconds", 60.0)
    if request_window_seconds <= 0:
        raise ValueError(f"sources.{source_key}.request_window_seconds must be > 0")
    if "base_url" not in raw:
        raise ValueError(f"sources.{source_key}.base_url is required")
    return SourceConfig(
        source_key=source_key,
        enabled=_get_bool(raw, "enabled", True),
        base_url=_get_str(raw, "base_url", ""),
        page_size=page_size,
        display_name=_get_str(raw, "display_name", source_key),
        site_url=_get_str(raw, "site_url", ""),
        scope=scope,
        min_request_interval_seconds=_get_float(raw, "min_request_interval_seconds", 0.0),
        kind=kind_raw,
        min_run_interval_seconds=_get_float(raw, "min_run_interval_seconds", 0.0),
        scopes=scopes,
        adapter=adapter,
        authority_tier=authority_tier,
        retention=retention,
        auto_match=_get_bool(raw, "auto_match", True),
        max_requests_in_window=max_requests_in_window,
        request_window_seconds=request_window_seconds,
        availability=availability,
        avoid_minute=avoid_minute,
    )


def provider_hosts(config: Config) -> frozenset[str]:
    """Hosts owned by the configured providers themselves.

    Listing URLs on these hosts are provider-owned (aggregator/redirect) links,
    not canonical employer posting URLs, so they never drive a match.
    """
    from urllib.parse import urlsplit

    hosts: set[str] = set()
    for source in config.sources.values():
        for url in (source.site_url, source.base_url):
            if not url:
                continue
            try:
                host = urlsplit(url).hostname
            except ValueError:
                continue
            if host:
                hosts.add(host.lower())
    return frozenset(hosts)


def source_tiers(config: Config) -> dict[str, int]:
    """Per-source field-resolution authority tiers from configuration."""
    return {key: source.authority_tier for key, source in config.sources.items()}


def canonical_url_patterns(config: Config) -> tuple[re.Pattern[str], ...]:
    """Compiled posting-level URL patterns that may drive an automatic merge.

    A listing URL is only canonical identity evidence when it matches one of
    these host-anchored, id-bearing patterns (ADR 0003) AND its host is not
    one of the configured providers' own hosts.
    """
    patterns: list[re.Pattern[str]] = []
    for raw in config.matching.canonical_url_patterns:
        try:
            patterns.append(re.compile(raw))
        except re.error as exc:
            raise ValueError(f"invalid canonical_url_patterns entry {raw!r}: {exc}") from exc
    return tuple(patterns)


def matchable_sources(config: Config) -> frozenset[str]:
    """Source keys whose occurrences may join automatic cross-source matching."""
    return frozenset(key for key, source in config.sources.items() if source.auto_match)


def matching_config(config: Config) -> MatchingConfig:
    """Assemble the planner's MatchingConfig from the loaded configuration.

    M04A (ADR 0006): board bindings and typed ATS posting-host profiles come
    from the [[boards]] registry (vendor profiles in roleradar.registry), and
    upstream claims only through explicit [[matching.upstream_claims]]
    decoders. Persisted (durable) bindings are merged in by the planner.
    """
    from roleradar.catalog.planner import MatchingConfig, UpstreamClaimDecoder
    from roleradar.registry import ats_host_profiles

    registry = config.registry
    boards = registry.board_refs()
    index = dict(registry.board_index)
    decoders = tuple(
        UpstreamClaimDecoder(
            aggregator=claim.aggregator,
            vendor=claim.vendor,
            tenant_pattern=VENDOR_PROFILES[claim.vendor].tenant_pattern,
            id_pattern=VENDOR_PROFILES[claim.vendor].id_pattern,
        )
        for claim in config.matching.upstream_claims
    )
    return MatchingConfig(
        provider_hosts=provider_hosts(config),
        canonical_url_patterns=canonical_url_patterns(config),
        ats_profiles=ats_host_profiles(),
        boards=boards,
        board_index=index,
        upstream_decoders=decoders,
        matchable_sources=matchable_sources(config),
        non_matchable_sources=frozenset(
            key for key, source in config.sources.items() if not source.auto_match
        ),
        source_vendors={
            key: ADAPTER_KIND_VENDORS.get(source.provider_kind)
            for key, source in config.sources.items()
        },
    )


def request_groups_for_host(config: Config, host: str | None) -> tuple[RequestGroup, ...]:
    """The configured request groups a host belongs to (usually 0 or 1)."""
    return config.groups_for_host(host)


def _parse_request_groups(raw: object) -> tuple[RequestGroup, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list) or not all(isinstance(g, dict) for g in raw):
        raise ValueError("request_groups must be a list of tables ([[request_groups]])")
    groups: list[RequestGroup] = []
    seen_hosts: dict[str, str] = {}
    seen_names: set[str] = set()
    for entry in raw:
        name = entry.get("name")
        hosts_raw = entry.get("hosts")
        if not isinstance(name, str) or not name:
            raise ValueError("each request_groups entry needs a non-empty 'name'")
        if name in seen_names:
            raise ValueError(f"duplicate request_groups name {name!r}")
        seen_names.add(name)
        if (
            not isinstance(hosts_raw, list)
            or not hosts_raw
            or not all(isinstance(h, str) and h for h in hosts_raw)
        ):
            raise ValueError(f"request_groups {name!r} needs a non-empty 'hosts' list of strings")
        hosts = [h.lower() for h in hosts_raw]
        for host in hosts:
            if host in seen_hosts:
                raise ValueError(
                    f"host {host!r} belongs to both request groups {seen_hosts[host]!r} and "
                    f"{name!r}; request-group hosts must be disjoint"
                )
            seen_hosts[host] = name
        group = RequestGroup(
            name=name,
            hosts=hosts,
            max_requests_in_window=_get_int(entry, "max_requests_in_window", 0),
            request_window_seconds=_get_float(entry, "request_window_seconds", 60.0),
            min_request_interval_seconds=_get_float(entry, "min_request_interval_seconds", 0.0),
        )
        if group.max_requests_in_window < 0:
            raise ValueError(f"request_groups {name!r}: max_requests_in_window must be >= 0")
        if group.request_window_seconds <= 0:
            raise ValueError(f"request_groups {name!r}: request_window_seconds must be > 0")
        groups.append(group)
    return tuple(groups)


def _check_pass_limited_kinds(sources: dict[str, SourceConfig]) -> None:
    """Reject duplicate ACTIVE instances of pass-limited provider kinds.

    Jobicy's fair use allows at most one automated pass per hour across all
    configured instances; the supported shape is one instance with named
    scopes (the shared request group still shares the request quota).
    """
    by_kind: dict[str, list[str]] = {}
    for key, source in sources.items():
        if source.enabled and source.provider_kind in PASS_LIMITED_KINDS:
            by_kind.setdefault(source.provider_kind, []).append(key)
    for kind, keys in by_kind.items():
        if len(keys) > 1:
            raise ValueError(
                f"provider kind {kind!r} allows at most one enabled instance (pass limit is "
                f"shared across instances); got {sorted(keys)} — use named scopes on a single "
                f"instance instead"
            )


def _check_source_board_links(sources: dict[str, SourceConfig], registry: BoardRegistry) -> None:
    """M04A (ADR 0006): a board-scoped ATS source resolves through the registry.

    - A source whose provider kind is a board-scoped ATS vendor (e.g. ashby)
      MUST have its namespace registered as a board; the adapter endpoint,
      catalog identity and policy references then resolve through the registry.
    - Only board state `enabled` may be `enabled = true`: blocked, lookup-only,
      retired and staged entries make no requests.
    - The configured endpoint must equal the registry-derived API origin for
      the board's (vendor, endpoint family, region), and the adapter board
      token (`adapter.board`) must equal the registered tenant.
    - A scope declaring `snapshot=complete_board` requires a snapshot-capable
      (certified) board: new boards stay positive-only until reviewed.
    - Lever boards (M04B1) are collected from the ungrouped, unfiltered list:
      any scope parameter is rejected, because the documented `location`,
      `team`, `department`, `commitment`, `level` and `group` query filters
      would silently narrow the observed scope.
    - A non-ATS source key that collides with a board namespace is rejected so
      policy references stay namespaced.
    Non-ATS sources without a board binding keep working from plain config.
    """
    for key, source in sorted(sources.items()):
        vendor = ADAPTER_KIND_VENDORS.get(source.provider_kind)
        board = registry.boards.get(key)
        if vendor is None:
            if board is not None:
                raise ValueError(
                    f"sources.{key}: namespace is registered as a {board.vendor!r} board, but "
                    f"provider kind {source.provider_kind!r} is not that vendor's adapter; "
                    "policy references must stay namespaced to one board"
                )
            continue
        if board is None:
            raise ValueError(
                f"sources.{key}: provider kind {source.provider_kind!r} is board-scoped "
                f"(vendor {vendor!r}); register namespace {key!r} in [[boards]] so the "
                "adapter endpoint, catalog identity and policy resolve through the registry"
            )
        if board.vendor != vendor:
            raise ValueError(
                f"sources.{key}: board registered for vendor {board.vendor!r} but source kind "
                f"{source.provider_kind!r} serves vendor {vendor!r}"
            )
        if source.enabled and board.state != "enabled":
            raise ValueError(
                f"sources.{key}: enabled = true requires board state 'enabled'; the registered "
                f"board is {board.state!r} (blocked/lookup-only/retired/staged entries make "
                "no requests)"
            )
        profile = VENDOR_PROFILES[board.vendor]
        endpoint = profile.families[board.endpoint_family]
        origin = endpoint.origins.get(board.region)
        if origin is None:
            raise ValueError(
                f"boards.{key}: no endpoint origin for family {board.endpoint_family!r} in "
                f"region {board.region!r}"
            )
        if source.base_url.rstrip("/") != origin:
            raise ValueError(
                f"sources.{key}.base_url must be the registry endpoint origin {origin!r} for "
                f"vendor {board.vendor!r} / family {board.endpoint_family!r} / region "
                f"{board.region!r} (got {source.base_url!r})"
            )
        if (
            board.vendor in ("ashby", "lever")
            and source.adapter.get("board", "").strip() != board.tenant
        ):
            raise ValueError(
                f"sources.{key}.adapter.board must equal the registered tenant "
                f"{board.tenant!r} (got {source.adapter.get('board')!r})"
            )
        if not board.snapshot_capable and any(
            params.get("snapshot") == "complete_board" for params in source.all_scopes().values()
        ):
            raise ValueError(
                f"sources.{key}: a scope declares snapshot=complete_board but board {key!r} "
                "is not snapshot_capable; new boards stay positive-only until omission "
                "validation is independently reviewed"
            )
        if board.vendor == "lever" and any(params for params in source.all_scopes().values()):
            raise ValueError(
                f"sources.{key}: Lever boards are collected from the ungrouped, unfiltered "
                "postings list; scope parameters (location/team/department/commitment/level/"
                "group filters) are not supported — remove the scope parameters"
            )


def _check_live_lookup(
    raw: object, sources: dict[str, SourceConfig], registry: BoardRegistry
) -> LiveLookupSettings:
    """M04E (ADR 0007 C): validate the reviewed live lookup allowlist.

    The allowlist is a distinct config surface from per-source `enabled`:
    `enabled = false` continues to prevent ALL ingest/scheduler requests,
    while only allowlisted sources may be dispatched by the explicit
    user-initiated lookup action. Every allowlisted key must be a configured
    source whose namespace is a registered board of a board-scoped ATS vendor
    that has an adapter, and whose board state is not blocked/retired — SEB
    and any other unapproved board are simply not allowlisted and are
    rejected before network dispatch at runtime as well.
    """
    table = raw if isinstance(raw, dict) else {}
    if raw is not None and not isinstance(raw, dict):
        raise ValueError("[live_lookup] must be a table")
    allow_raw = table.get("allow", [])
    if not isinstance(allow_raw, list) or not all(isinstance(k, str) and k for k in allow_raw):
        raise ValueError("live_lookup.allow must be a list of source keys (strings)")
    allow: list[str] = []
    for key in allow_raw:
        if not _KEY_RE_LOCAL.match(key):
            raise ValueError(
                f"live_lookup.allow entry {key!r} is not a valid source key "
                "(^[a-z0-9][a-z0-9-]{0,49}$)"
            )
        if key in allow:
            raise ValueError(f"live_lookup.allow lists {key!r} more than once")
        source = sources.get(key)
        if source is None:
            raise ValueError(f"live_lookup.allow entry {key!r} is not a configured [sources.*] key")
        vendor = ADAPTER_KIND_VENDORS.get(source.provider_kind)
        board = registry.boards.get(key)
        if vendor is None or board is None:
            raise ValueError(
                f"live_lookup.allow entry {key!r}: the mode-C live lookup pilot supports only "
                "board-scoped ATS sources registered in [[boards]] with an adapter; register "
                "the board first and review the source's use before allowlisting it"
            )
        if board.vendor != vendor:
            raise ValueError(
                f"live_lookup.allow entry {key!r}: board registered for vendor {board.vendor!r} "
                f"but source kind {source.provider_kind!r} serves vendor {vendor!r}"
            )
        if board.state in ("blocked", "retired"):
            raise ValueError(
                f"live_lookup.allow entry {key!r}: board state is {board.state!r}; a blocked or "
                "retired board can never be looked up live"
            )
        allow.append(key)
    # M04F: the reviewed SEARCH allowlist — source-specific search actions for
    # lookup-only MCP sources with an exact pinned endpoint. The board
    # registry/binding rules belong to the board `allow` entries only.
    search_raw = table.get("search_allow", [])
    if not isinstance(search_raw, list) or not all(isinstance(k, str) and k for k in search_raw):
        raise ValueError("live_lookup.search_allow must be a list of source keys (strings)")
    from roleradar.providers.careersdenmark import (
        CAREERSDENMARK_MCP_URL,
        MAX_TOOL_LIMIT,
    )

    search_allow: list[str] = []
    for key in search_raw:
        if not _KEY_RE_LOCAL.match(key):
            raise ValueError(
                f"live_lookup.search_allow entry {key!r} is not a valid source key "
                "(^[a-z0-9][a-z0-9-]{0,49}$)"
            )
        if key in search_allow or key in allow:
            raise ValueError(f"live_lookup lists {key!r} more than once")
        source = sources.get(key)
        if source is None:
            raise ValueError(
                f"live_lookup.search_allow entry {key!r} is not a configured [sources.*] key"
            )
        if source.provider_kind != "careersdenmark":
            raise ValueError(
                f"live_lookup.search_allow entry {key!r}: only the reviewed MCP search kind "
                f"'careersdenmark' is supported for live search (kind is {source.provider_kind!r})"
            )
        if source.base_url != CAREERSDENMARK_MCP_URL:
            raise ValueError(
                f"live_lookup.search_allow entry {key!r}: base_url must be exactly the "
                f"server-approved endpoint {CAREERSDENMARK_MCP_URL!r} (got {source.base_url!r})"
            )
        search_allow.append(key)
    timeout = table.get("dispatch_timeout_seconds", LiveLookupSettings().dispatch_timeout_seconds)
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not 0 < float(timeout) <= 60
    ):
        raise ValueError("live_lookup.dispatch_timeout_seconds must be a number in (0, 60]")
    page_limit = table.get("page_limit", LiveLookupSettings().page_limit)
    if (
        isinstance(page_limit, bool)
        or not isinstance(page_limit, int)
        or not 1 <= page_limit <= 100
    ):
        raise ValueError("live_lookup.page_limit must be an integer between 1 and 100")
    defaults = LiveLookupSettings()
    search_page_rows = table.get("search_page_rows", defaults.search_page_rows)
    if (
        isinstance(search_page_rows, bool)
        or not isinstance(search_page_rows, int)
        or not 1 <= search_page_rows <= MAX_TOOL_LIMIT
    ):
        raise ValueError(
            f"live_lookup.search_page_rows must be an integer between 1 and {MAX_TOOL_LIMIT}"
        )
    search_max_pages = table.get("search_max_pages", defaults.search_max_pages)
    if (
        isinstance(search_max_pages, bool)
        or not isinstance(search_max_pages, int)
        or not 1 <= search_max_pages <= 2
    ):
        raise ValueError("live_lookup.search_max_pages must be an integer between 1 and 2")
    search_max_rows = table.get("search_max_rows", defaults.search_max_rows)
    if (
        isinstance(search_max_rows, bool)
        or not isinstance(search_max_rows, int)
        or not 1 <= search_max_rows <= 2 * MAX_TOOL_LIMIT
    ):
        raise ValueError(
            f"live_lookup.search_max_rows must be an integer between 1 and {2 * MAX_TOOL_LIMIT}"
        )
    marker_dir = table.get("embargo_marker_dir")
    if marker_dir is not None and (not isinstance(marker_dir, str) or not marker_dir.strip()):
        raise ValueError("live_lookup.embargo_marker_dir must be a non-empty path string")
    return LiveLookupSettings(
        allow=allow,
        search_allow=search_allow,
        dispatch_timeout_seconds=float(timeout),
        page_limit=page_limit,
        search_page_rows=search_page_rows,
        search_max_pages=search_max_pages,
        search_max_rows=search_max_rows,
        embargo_marker_dir=marker_dir,
    )


def embargo_marker_dir(config: Config) -> Path | None:
    """The configured fail-closed embargo recovery-marker directory, or None."""
    raw = config.live_lookup.embargo_marker_dir
    return Path(raw) if raw else None


def _check_private_exclusions(
    raw: object,
    deployment: PrivateDeployment | None,
    sources: dict[str, SourceConfig],
    live_lookup: LiveLookupSettings,
) -> frozenset[str] | None:
    """M09C (ADR 0009 follow-up): validate the private read-boundary exclusions.

    Fail closed on every invalid shape: the list is only valid in
    `tailscale-serve` mode (contradictory in local mode), each entry must be
    a well-formed, unique, CONFIGURED source key (unknown keys are rejected),
    and an excluded namespace must never appear on either reviewed live
    allowlist (`[live_lookup].allow` / `search_allow`) — that contradiction is
    a config error at startup, so the live surface can never dispatch or list
    excluded content.
    """
    if raw is None:
        return None
    if deployment is None:
        raise ValueError(
            "api.private_excluded_namespaces is only valid with api.deployment_mode = "
            "'tailscale-serve' (contradictory settings in local mode)"
        )
    if not isinstance(raw, list) or not all(isinstance(k, str) and k for k in raw):
        raise ValueError("api.private_excluded_namespaces must be a list of namespace strings")
    namespaces: list[str] = []
    for key in raw:
        if not _KEY_RE_LOCAL.match(key):
            raise ValueError(
                f"api.private_excluded_namespaces entry {key!r} is not a valid namespace key "
                "(^[a-z0-9][a-z0-9-]{0,49}$)"
            )
        if key in namespaces:
            raise ValueError(f"api.private_excluded_namespaces lists {key!r} more than once")
        if key not in sources:
            raise ValueError(
                f"api.private_excluded_namespaces entry {key!r} is not a configured [sources.*] "
                "key (unknown keys fail closed)"
            )
        namespaces.append(key)
    excluded = frozenset(namespaces)
    live = set(live_lookup.allow) | set(live_lookup.search_allow)
    overlap = sorted(excluded & live)
    if overlap:
        raise ValueError(
            "api.private_excluded_namespaces contradicts the reviewed live allowlists: "
            f"{overlap} is both excluded and live-allowlisted; remove it from [live_lookup] "
            "or from the exclusion list"
        )
    return excluded


def resolve_config_path(path: Path | None = None) -> Path:
    """The config file path that `load_config` would use (M09A.2: the
    scheduler-approval digest is computed over exactly this file)."""
    if path is not None:
        return path
    env_path = os.environ.get(ENV_CONFIG)
    if env_path:
        return Path(env_path)
    if Path(DEFAULT_CONFIG_NAME).exists():
        return Path(DEFAULT_CONFIG_NAME)
    return Path(EXAMPLE_CONFIG_NAME)


def load_config(path: Path | None = None) -> Config:
    path = resolve_config_path(path)
    with path.open("rb") as fh:
        raw = tomllib.load(fh)

    database_table = _table(raw, "database")
    env_url = os.environ.get(ENV_DATABASE_URL)
    database = DatabaseSettings(
        url=env_url if env_url else _get_str(database_table, "url", DatabaseSettings().url)
    )
    api_table = _table(raw, "api")
    raw_exclusions: object = api_table.get("private_excluded_namespaces")
    api = ApiSettings(
        host=_get_str(api_table, "host", ApiSettings().host),
        port=_get_int(api_table, "port", ApiSettings().port),
        # M09A.1 (ADR 0009): deployment mode + private origin/owner login.
        # Validated eagerly below so invalid shapes are config errors at
        # startup, never at request time.
        deployment_mode=_get_str(api_table, "deployment_mode", DEPLOYMENT_LOCAL),
        private_origin=_get_str_or_none(api_table, "private_origin"),
        tailscale_owner_login=_get_str_or_none(api_table, "tailscale_owner_login"),
        # M09C: raw list validated after sources + live allowlists are known.
        private_excluded_namespaces=(
            list(raw_exclusions) if isinstance(raw_exclusions, list) else None
        ),
    )
    deployment = private_deployment(
        api.deployment_mode, api.private_origin, api.tailscale_owner_login
    )
    http_table = _table(raw, "http")
    http = HttpBudgets(
        connect_timeout_seconds=_get_float(
            http_table, "connect_timeout_seconds", HttpBudgets().connect_timeout_seconds
        ),
        read_timeout_seconds=_get_float(
            http_table, "read_timeout_seconds", HttpBudgets().read_timeout_seconds
        ),
        attempts_per_page=_get_int(
            http_table, "attempts_per_page", HttpBudgets().attempts_per_page
        ),
        run_budget_seconds=_get_float(
            http_table, "run_budget_seconds", HttpBudgets().run_budget_seconds
        ),
    )
    area_table = _table(raw, "area")
    municipalities_raw = area_table.get("municipalities", list(DEFAULT_AREA_MUNICIPALITIES))
    if not isinstance(municipalities_raw, list) or not all(
        isinstance(m, str) for m in municipalities_raw
    ):
        raise ValueError("area.municipalities must be a list of strings")
    area = AreaSettings(municipalities=list(municipalities_raw))
    matching_table = _table(raw, "matching")
    patterns_raw = matching_table.get(
        "canonical_url_patterns", list(DEFAULT_CANONICAL_URL_PATTERNS)
    )
    if not isinstance(patterns_raw, list) or not all(
        isinstance(p, str) and p for p in patterns_raw
    ):
        raise ValueError("matching.canonical_url_patterns must be a list of non-empty strings")
    # M04A: matching.ats_posting_rules is superseded by the [[boards]] registry
    # (ADR 0006). A legacy entry identical to the old built-in Ashby rule is
    # accepted and ignored (the registry derives the same typed profile);
    # anything else is a config error — custom ATS rules can no longer bypass
    # the registry.
    legacy_ats_rules = matching_table.get("ats_posting_rules")
    if legacy_ats_rules is not None:
        if not isinstance(legacy_ats_rules, list) or not all(
            isinstance(r, dict) for r in legacy_ats_rules
        ):
            raise ValueError("matching.ats_posting_rules must be a list of tables")
        for raw_rule in legacy_ats_rules:
            if (
                raw_rule.get("vendor") == "ashby"
                and raw_rule.get("host") == "jobs.ashbyhq.com"
                and raw_rule.get("pattern")
                == r"^https://jobs\.ashbyhq\.com/(?P<tenant>[^/]+)/(?P<id>[0-9a-fA-F-]{36})$"
            ):
                continue
            raise ValueError(
                "matching.ats_posting_rules is superseded by the [[boards]] registry (ADR "
                "0006); remove the entry — typed ATS posting-host profiles are derived from "
                "the registered vendor profiles and resolved through the registry"
            )
    claims_raw = matching_table.get("upstream_claims", list(DEFAULT_UPSTREAM_CLAIMS))
    if not isinstance(claims_raw, list) or not all(isinstance(c, dict) for c in claims_raw):
        raise ValueError("matching.upstream_claims must be a list of tables")
    claims: list[UpstreamClaim] = []
    for raw_claim in claims_raw:
        aggregator = raw_claim.get("aggregator")
        vendor = raw_claim.get("vendor")
        fmt = raw_claim.get("format", "tenant:id")
        if not isinstance(aggregator, str) or not aggregator:
            raise ValueError("each matching.upstream_claims entry needs a non-empty 'aggregator'")
        if not isinstance(vendor, str) or vendor not in VENDOR_PROFILES:
            raise ValueError(
                f"matching.upstream_claims vendor must be one of {sorted(VENDOR_PROFILES)}"
            )
        if fmt != "tenant:id":
            raise ValueError("matching.upstream_claims format must be 'tenant:id'")
        claims.append(UpstreamClaim(aggregator=aggregator, vendor=vendor, format=fmt))
    matching = MatchingSettings(canonical_url_patterns=list(patterns_raw), upstream_claims=claims)
    availability_table = _table(raw, "availability")
    availability = AvailabilityDefaults(
        observation_max_age_seconds=_get_float(
            availability_table,
            "observation_max_age_seconds",
            DEFAULT_OBSERVATION_MAX_AGE_SECONDS,
        ),
        verification_max_age_seconds=_get_float(
            availability_table,
            "verification_max_age_seconds",
            DEFAULT_VERIFICATION_MAX_AGE_SECONDS,
        ),
        status_freshness_budget_seconds=_get_float(
            availability_table,
            "status_freshness_budget_seconds",
            DEFAULT_STATUS_FRESHNESS_BUDGET_SECONDS,
        ),
    )
    for key, value in (
        ("observation_max_age_seconds", availability.observation_max_age_seconds),
        ("verification_max_age_seconds", availability.verification_max_age_seconds),
        ("status_freshness_budget_seconds", availability.status_freshness_budget_seconds),
    ):
        if value <= 0:
            raise ValueError(f"availability.{key} must be > 0")
    request_groups = _parse_request_groups(raw.get("request_groups"))
    sources_raw = raw.get("sources", {})
    if not isinstance(sources_raw, dict):
        raise ValueError("[sources] must be a table")
    sources = {key: _source_config(key, value, availability) for key, value in sources_raw.items()}
    if not sources:
        raise ValueError("config must define at least one source under [sources.*]")
    _check_pass_limited_kinds(sources)
    # M04A: typed employer/board registry (ADR 0006) + source↔board linkage.
    registry = parse_registry(raw.get("employers"), raw.get("boards"))
    _check_source_board_links(sources, registry)
    # M04E: reviewed mode-C live lookup allowlist (ADR 0007 C), validated after
    # the registry so allowlisted keys are known registered boards.
    live_lookup = _check_live_lookup(raw.get("live_lookup"), sources, registry)
    # M09C (ADR 0009 follow-up): validated private read-boundary exclusions,
    # checked against the live allowlists so an excluded namespace can never be
    # live-dispatched (fail closed on contradictory allowlists).
    private_excluded = _check_private_exclusions(
        api_table.get("private_excluded_namespaces"), deployment, sources, live_lookup
    )
    # M04F review fix: resolve a relative embargo marker dir against the config
    # file's directory so all processes share the same recovery markers.
    if live_lookup.embargo_marker_dir is not None:
        marker = Path(live_lookup.embargo_marker_dir)
        if not marker.is_absolute():
            marker = path.resolve().parent / marker
        live_lookup.embargo_marker_dir = str(marker)
    # M06A: the private preference profile path resolves against the config
    # file's directory (like the embargo marker dir). A missing file is NOT an
    # error: the neutral default profile applies. An existing but invalid file
    # is a config error.
    ranking_table = _table(raw, "ranking")
    profile_path_raw = ranking_table.get("profile_path", DEFAULT_PROFILE_NAME)
    if profile_path_raw is not None and not isinstance(profile_path_raw, str):
        raise ValueError('ranking.profile_path must be a path string ("" disables the lookup)')
    # An empty string disables the profile lookup entirely (TOML has no null).
    profile_path: str | None = (
        profile_path_raw.strip()
        if isinstance(profile_path_raw, str) and profile_path_raw.strip()
        else None
    )
    profile = _neutral_ranking_profile()
    profile_source = "default"
    if profile_path is not None:
        profile_file = Path(profile_path)
        if not profile_file.is_absolute():
            profile_file = path.resolve().parent / profile_file
        if profile_file.exists():
            from roleradar.catalog.ranking import load_profile

            profile = load_profile(profile_file)
            profile_source = "file"
    ranking = RankingSettings(
        profile_path=profile_path, profile=profile, profile_source=profile_source
    )
    for claim in matching.upstream_claims:
        if not _KEY_RE_LOCAL.match(claim.aggregator):
            raise ValueError(
                f"matching.upstream_claims aggregator {claim.aggregator!r} is not a valid "
                "source key"
            )
    return Config(
        database=database,
        api=api,
        http=http,
        area=area,
        matching=matching,
        sources=sources,
        registry=registry,
        availability=availability,
        request_groups=request_groups,
        live_lookup=live_lookup,
        ranking=ranking,
        deployment=deployment,
        private_excluded_namespaces=private_excluded,
    )


def _table(raw: dict[str, object], key: str) -> dict[str, object]:
    value = raw.get(key, {})
    if not isinstance(value, dict):
        raise ValueError(f"[{key}] must be a table")
    return value
