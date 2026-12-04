"""M04A registry validation tests (ADR 0006): typed employers/boards parsing,
uniqueness in both directions, vendor/region/tenant validation, namespaced
policy linkage, enabled-state gating, and strict typed ATS URL parsing.

Synthetic config only; no network.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from roleradar.config import load_config
from roleradar.registry import (
    VENDOR_PROFILES,
    parse_posting_url,
    parse_registry,
)

EMPLOYER = """
[[employers]]
key = "teton-ai"
display_name = "Teton AI"
aliases = ["Teton"]
[[employers.evidence]]
date = "2026-12-02"
kind = "employer-careers-links-board"
ref = "https://www.teton.ai/company/career"
"""

BOARD = """
[[boards]]
namespace = "ashby-teton"
employer = "teton-ai"
vendor = "ashby"
endpoint_family = "posting-api"
region = "global"
tenant = "teton"
state = "enabled"
snapshot_capable = true
[[boards.evidence]]
date = "2026-12-02"
kind = "employer-careers-links-board"
ref = "https://www.teton.ai/company/career"
"""

SOURCE = """
[sources.ashby-teton]
kind = "ashby"
enabled = true
base_url = "https://api.ashbyhq.com/posting-api/job-board"
page_size = 100
[sources.ashby-teton.adapter]
board = "teton"
[sources.ashby-teton.scopes.default]
snapshot = "complete_board"
"""


DUMMY_SOURCE = """
[sources.freehire]
kind = "freehire"
base_url = "https://freehire.test/api"
page_size = 5
"""


def _toml(*blocks: str) -> str:
    return '[database]\nurl = "postgresql+psycopg://u:p@127.0.0.1:5432/db"\n' + "".join(blocks)


def write(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(body)
    return path


def test_example_config_loads_and_validates() -> None:
    config = load_config(Path("config.example.toml"))
    boards = config.registry.boards
    assert boards["ashby-teton"].state == "enabled"
    assert boards["ashby-toogoodtogo"].state == "staged"
    assert boards["ashby-corti"].state == "staged"
    assert boards["ashby-light-inc"].state == "lookup-only"
    # staged/lookup-only sources ship disabled and positive-only
    for key in ("ashby-toogoodtogo", "ashby-corti", "ashby-light-inc"):
        src = config.sources[key]
        assert src.enabled is False
        assert all(p.get("snapshot") != "complete_board" for p in src.all_scopes().values())
    # existing boards keep their intervals through the compatibility check
    assert config.sources["ashby-teton"].min_run_interval_seconds == 3600
    assert config.sources["ashby-pandektes"].min_run_interval_seconds == 3600
    # reviewable cadence defaults for newly approved boards: 12h / 24h
    assert config.sources["ashby-toogoodtogo"].min_run_interval_seconds == 43200
    assert config.sources["ashby-corti"].min_run_interval_seconds == 86400
    # Pleo has an employer entry but NO board (unverified association)
    assert "pleo" in config.registry.employers
    assert all(b.employer != "pleo" for b in boards.values())
    # the ashby shared request group keeps the 60s minimum
    group = next(g for g in config.request_groups if g.name == "ashby-posting-api")
    assert group.min_request_interval_seconds == 60.0
    assert any(host == "api.ashbyhq.com" for host in group.hosts)


def test_valid_minimal_registry_loads(tmp_path: Path) -> None:
    config = load_config(write(tmp_path, _toml(EMPLOYER, BOARD, SOURCE)))
    assert config.registry.boards["ashby-teton"].tenant == "teton"
    assert config.registry.board_index[("ashby", "global", "teton")] == "ashby-teton"


def test_duplicate_employer_key_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="duplicate employer key"):
        load_config(write(tmp_path, _toml(EMPLOYER, EMPLOYER, DUMMY_SOURCE)))


def test_duplicate_board_namespace_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="duplicate board namespace"):
        load_config(write(tmp_path, _toml(EMPLOYER, BOARD, BOARD, DUMMY_SOURCE)))


def test_duplicate_board_identity_tuple_rejected(tmp_path: Path) -> None:
    other = BOARD.replace('namespace = "ashby-teton"', 'namespace = "ashby-teton-2"')
    with pytest.raises(ValueError, match="duplicate board identity"):
        load_config(write(tmp_path, _toml(EMPLOYER, BOARD, other, DUMMY_SOURCE)))


def test_conflicting_reverse_mapping_rejected(tmp_path: Path) -> None:
    # The reverse resolution key is (vendor, region, tenant); a second board
    # with the same tenant in the same region but a different site_selector
    # still conflicts (the tuple differs, the reverse mapping does not).
    with pytest.raises(ValueError, match="conflicting reverse mapping"):
        parse_registry(
            [
                {
                    "key": "teton-ai",
                    "display_name": "T",
                    "evidence": [{"date": "2026-12-02", "kind": "k", "ref": "r"}],
                }
            ],
            [
                {
                    "namespace": "ashby-teton",
                    "employer": "teton-ai",
                    "vendor": "ashby",
                    "endpoint_family": "posting-api",
                    "region": "global",
                    "tenant": "teton",
                    "state": "enabled",
                    "evidence": [{"date": "2026-12-02", "kind": "k", "ref": "r"}],
                },
                {
                    "namespace": "ashby-teton-alt",
                    "employer": "teton-ai",
                    "vendor": "ashby",
                    "endpoint_family": "posting-api",
                    "region": "global",
                    "tenant": "teton",
                    "site_selector": "alt",
                    "state": "staged",
                    "evidence": [{"date": "2026-12-02", "kind": "k", "ref": "r"}],
                },
            ],
        )


def test_same_tenant_different_regions_is_allowed_and_distinct(tmp_path: Path) -> None:
    # Lever global + EU with the same tenant string: two distinct boards that
    # must never merge automatically.
    body = _toml(
        EMPLOYER,
        """
[[boards]]
namespace = "lever-acme"
employer = "teton-ai"
vendor = "lever"
endpoint_family = "postings-api"
region = "global"
tenant = "acme"
state = "staged"
[[boards.evidence]]
date = "2026-12-03"
kind = "k"
ref = "r"

[[boards]]
namespace = "lever-eu-acme"
employer = "teton-ai"
vendor = "lever"
endpoint_family = "postings-api"
region = "eu"
tenant = "acme"
state = "staged"
[[boards.evidence]]
date = "2026-12-03"
kind = "k"
ref = "r"
""",
    )
    config = load_config(write(tmp_path, body + DUMMY_SOURCE))
    assert config.registry.board_index[("lever", "global", "acme")] == "lever-acme"
    assert config.registry.board_index[("lever", "eu", "acme")] == "lever-eu-acme"


def test_invalid_vendor_region_family_tenant_state_rejected(tmp_path: Path) -> None:
    base = dict(
        namespace="x",
        employer="teton-ai",
        vendor="ashby",
        endpoint_family="posting-api",
        region="global",
        tenant="teton",
        state="enabled",
        evidence=[{"date": "2026-12-02", "kind": "k", "ref": "r"}],
    )
    employers = [
        {
            "key": "teton-ai",
            "display_name": "T",
            "evidence": [{"date": "2026-12-02", "kind": "k", "ref": "r"}],
        }
    ]

    def bad(**overrides) -> None:
        entry = {**base, **overrides}
        with pytest.raises(ValueError):
            parse_registry(employers, [entry])

    bad(vendor="workday")  # unknown vendor selector
    bad(region="eu")  # ashby has no EU region
    bad(endpoint_family="rss")  # not an ashby family
    bad(tenant="Teton")  # case must match official evidence (lowercase)
    bad(tenant="../etc")  # charset violation
    bad(state="maybe")
    bad(evidence=[])  # dated evidence required
    bad(evidence=[{"date": "2026-13-40", "kind": "k", "ref": "r"}])  # not a real date
    bad(evidence=[{"date": "2026-12-02", "kind": "", "ref": "r"}])
    bad(snapshot_capable="yes")


def test_enabled_requires_adapter_vendor(tmp_path: Path) -> None:
    # greenhouse has no adapter yet (M04B): it can never be state=enabled.
    body = _toml(
        EMPLOYER,
        """
[[boards]]
namespace = "greenhouse-acme"
employer = "teton-ai"
vendor = "greenhouse"
endpoint_family = "board-api"
region = "global"
tenant = "acme"
state = "enabled"
[[boards.evidence]]
date = "2026-12-03"
kind = "k"
ref = "r"
""",
    )
    with pytest.raises(ValueError, match="no adapter yet"):
        load_config(write(tmp_path, body + DUMMY_SOURCE))


def test_ats_kind_source_requires_registered_board(tmp_path: Path) -> None:
    body = _toml(
        """
[sources.ashby-rogue]
kind = "ashby"
enabled = true
base_url = "https://api.ashbyhq.com/posting-api/job-board"
page_size = 100
[sources.ashby-rogue.adapter]
board = "rogue"
"""
    )
    with pytest.raises(ValueError, match="register namespace 'ashby-rogue' in \[\[boards\]\]"):
        load_config(write(tmp_path, body))


def test_non_enabled_board_states_prevent_enabled_source(tmp_path: Path) -> None:
    for state in ("staged", "lookup-only", "blocked", "retired"):
        body = _toml(
            EMPLOYER,
            BOARD.replace('state = "enabled"', f'state = "{state}"')
            .replace("snapshot_capable = true", "snapshot_capable = false")
            .replace('snapshot = "complete_board"', ""),
            SOURCE.replace('snapshot = "complete_board"', ""),
        )
        with pytest.raises(ValueError, match="requires board state 'enabled'"):
            load_config(write(tmp_path, body))


def test_endpoint_and_adapter_must_match_registry(tmp_path: Path) -> None:
    # wrong base_url
    body = _toml(
        EMPLOYER,
        BOARD,
        SOURCE.replace("https://api.ashbyhq.com/posting-api/job-board", "https://ashby.test/api"),
    )
    with pytest.raises(ValueError, match="base_url must be the registry endpoint origin"):
        load_config(write(tmp_path, body))
    # wrong adapter.board
    body = _toml(EMPLOYER, BOARD, SOURCE.replace('board = "teton"', 'board = "other"'))
    with pytest.raises(ValueError, match=r"adapter.board must equal the registered tenant"):
        load_config(write(tmp_path, body))


def test_snapshot_scope_requires_certified_board(tmp_path: Path) -> None:
    body = _toml(
        EMPLOYER,
        BOARD.replace("snapshot_capable = true", "snapshot_capable = false"),
        SOURCE,
    )
    with pytest.raises(ValueError, match="not snapshot_capable"):
        load_config(write(tmp_path, body))


def test_non_ats_source_cannot_take_a_board_namespace(tmp_path: Path) -> None:
    body = _toml(
        EMPLOYER,
        BOARD,
        """
[sources.ashby-teton]
kind = "freehire"
base_url = "https://freehire.test/api"
page_size = 5
""",
    )
    with pytest.raises(ValueError, match="policy references must stay namespaced"):
        load_config(write(tmp_path, body))


def test_non_ats_sources_work_without_registry(tmp_path: Path) -> None:
    body = _toml(
        """
[sources.freehire]
kind = "freehire"
base_url = "https://freehire.test/api"
page_size = 5
"""
    )
    config = load_config(write(tmp_path, body))
    assert config.registry.boards == {}
    assert config.sources["freehire"].enabled is True


def test_upstream_claims_validation(tmp_path: Path) -> None:
    body = _toml(
        """
[matching]
[[matching.upstream_claims]]
aggregator = "freehire"
vendor = "greenhouse"
format = "tenant:id"
[sources.freehire]
base_url = "https://freehire.test/api"
page_size = 5
"""
    )
    # greenhouse claim decoder is allowed to be configured (verified mapping
    # is a review decision), but a bad vendor/format is not:
    config = load_config(write(tmp_path, body))
    assert config.matching.upstream_claims[0].vendor == "greenhouse"
    bad = body.replace('vendor = "greenhouse"', 'vendor = "workday"')
    with pytest.raises(ValueError, match="upstream_claims vendor"):
        load_config(write(tmp_path, bad))
    bad2 = body.replace('format = "tenant:id"', 'format = "uuid"')
    with pytest.raises(ValueError, match="format must be 'tenant:id'"):
        load_config(write(tmp_path, bad2))


# ---------------------------------------------------------------------------
# Strict typed ATS posting-URL parsing (ADR 0006)
# ---------------------------------------------------------------------------

ASHBY = VENDOR_PROFILES["ashby"].posting_hosts[0]
LEVER_GLOBAL = next(p for p in VENDOR_PROFILES["lever"].posting_hosts if p.region == "global")
LEVER_EU = next(p for p in VENDOR_PROFILES["lever"].posting_hosts if p.region == "eu")
GH = VENDOR_PROFILES["greenhouse"].posting_hosts[0]


def test_parse_posting_url_accepts_canonical_query_and_apply_variants() -> None:
    uid = "11111111-1111-4111-8111-111111111111"
    assert parse_posting_url(ASHBY, f"https://jobs.ashbyhq.com/teton/{uid}") == ("teton", uid)
    # tracking query is permitted and canonicalized away
    assert parse_posting_url(ASHBY, f"https://jobs.ashbyhq.com/teton/{uid}?utm_source=x") == (
        "teton",
        uid,
    )
    # evidenced apply-route variant canonicalizes to the same posting
    assert parse_posting_url(ASHBY, f"https://jobs.ashbyhq.com/teton/{uid}/apply") == (
        "teton",
        uid,
    )


def test_parse_posting_url_rejects_malformed_variants() -> None:
    uid = "11111111-1111-4111-8111-111111111111"
    assert parse_posting_url(ASHBY, f"http://jobs.ashbyhq.com/teton/{uid}") is None  # not https
    assert parse_posting_url(ASHBY, f"https://user:pw@jobs.ashbyhq.com/teton/{uid}") is None
    assert parse_posting_url(ASHBY, f"https://jobs.ashbyhq.com:8443/teton/{uid}") is None  # port
    assert (
        parse_posting_url(ASHBY, f"https://www.jobs.ashbyhq.com/teton/{uid}") is None
    )  # subdomain
    assert parse_posting_url(ASHBY, f"https://jobs.ashbyhq.com/teton/{uid}/") is None  # trailing /
    assert parse_posting_url(ASHBY, f"https://jobs.ashbyhq.com/teton/{uid}/apply/x") is None
    assert parse_posting_url(ASHBY, "https://jobs.ashbyhq.com/teton") is None  # no ID
    assert parse_posting_url(ASHBY, "https://jobs.ashbyhq.com/teton/not-a-uuid") is None
    assert parse_posting_url(ASHBY, f"https://jobs.ashbyhq.com/Teton/{uid}") is None  # case
    assert parse_posting_url(ASHBY, "not a url") is None
    assert parse_posting_url(ASHBY, f"https://jobs.ashbyhq.com/teton/{uid}#frag") == (
        "teton",
        uid,
    )  # fragment ignored with canonicalization


def test_lever_region_hosts_are_distinct() -> None:
    uid = "22222222-2222-4222-8222-222222222222"
    assert parse_posting_url(LEVER_GLOBAL, f"https://jobs.lever.co/acme/{uid}") == ("acme", uid)
    assert parse_posting_url(LEVER_EU, f"https://jobs.eu.lever.co/acme/{uid}") == ("acme", uid)
    # the global profile does not accept the EU host and vice versa
    assert parse_posting_url(LEVER_GLOBAL, f"https://jobs.eu.lever.co/acme/{uid}") is None
    assert parse_posting_url(LEVER_EU, f"https://jobs.lever.co/acme/{uid}") is None


def test_greenhouse_numeric_id_shape() -> None:
    assert parse_posting_url(GH, "https://boards.greenhouse.io/acme/jobs/12345") == (
        "acme",
        "12345",
    )
    assert parse_posting_url(GH, "https://boards.greenhouse.io/acme/jobs/abc") is None
    # the EU hosted board host is deliberately NOT profiled (region unverified)
    assert parse_posting_url(GH, "https://job-boards.eu.greenhouse.io/acme/jobs/1") is None


def test_registry_resolves_by_namespace_not_key_prefix() -> None:
    # A board whose namespace does NOT look like <vendor>-<tenant> still
    # resolves through the registry (misleading arbitrary source keys are fine).
    registry = parse_registry(
        [
            {
                "key": "acme",
                "display_name": "Acme",
                "evidence": [{"date": "2026-12-03", "kind": "k", "ref": "r"}],
            }
        ],
        [
            {
                "namespace": "acme-main-board",
                "employer": "acme",
                "vendor": "ashby",
                "endpoint_family": "posting-api",
                "region": "global",
                "tenant": "acme",
                "state": "enabled",
                "evidence": [{"date": "2026-12-03", "kind": "k", "ref": "r"}],
            }
        ],
    )
    assert registry.board_index[("ashby", "global", "acme")] == "acme-main-board"
    assert "acme-main-board" in registry.boards


def test_ats_hosts_never_use_canonical_fallback_pattern() -> None:
    # Even if a legacy config still lists an ATS host pattern in
    # canonical_url_patterns, the planner must not apply it on an ATS host:
    # covered behaviorally in test_m04a_identity (greenhouse host + pattern).
    patterns = (re.compile(r"^https://boards\.greenhouse\.io/[^/]+/jobs/\d+"),)
    from roleradar.catalog.planner import MatchingConfig, _posting_keys
    from roleradar.models import SourceOccurrence

    occ = SourceOccurrence(
        source_key="jobicy",
        external_id="j-1",
        vacancy_id=1,
        title="T",
        listing_url="https://boards.greenhouse.io/acme/jobs/9",
    )
    mc = MatchingConfig(
        provider_hosts=frozenset(),
        canonical_url_patterns=patterns,
        ats_profiles=VENDOR_PROFILES["greenhouse"].posting_hosts,
        boards={},
        board_index={},
    )
    keys, _incompatible = _posting_keys(occ, mc)
    # greenhouse-acme is NOT registered -> no key at all (no canonical
    # fallback on an ATS host either).
    assert keys == frozenset()
