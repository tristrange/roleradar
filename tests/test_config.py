"""Config loading: provider registry kinds, named scopes, source-level limits.

Covers the M02A configuration surface: [sources.<key>.scopes.<name>] tables,
the legacy [sources.<key>.scope] default, kind/adapter tables, and
min_run_interval_seconds.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from roleradar.config import SourceConfig, load_config
from roleradar.providers.ashby import AshbyProvider
from roleradar.providers.base import build_provider
from roleradar.providers.freehire import FreehireProvider
from roleradar.providers.jobicy import JobicyProvider
from tests.conftest import make_source_config

BASE_TOML = """
[database]
url = "postgresql+psycopg://u:p@127.0.0.1:5432/db"

[[employers]]
key = "teton-ai"
display_name = "Teton AI"
[[employers.evidence]]
date = "2026-12-02"
kind = "employer-careers-links-board"
ref = "https://www.teton.ai/company/career"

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

[sources.freehire]
kind = "freehire"
base_url = "https://freehire.test/api"
page_size = 10
min_request_interval_seconds = 0.5
min_run_interval_seconds = 0
[sources.freehire.scope]
cities = "Copenhagen"
[sources.freehire.scopes.remote-dk]
work_mode = "remote"
countries = "DK"

[sources.jobicy]
base_url = "https://jobicy.test/api/jobs"
page_size = 10
min_request_interval_seconds = 1.0
min_run_interval_seconds = 3660
[sources.jobicy.scopes.eu-anywhere]
geo = "europe,anywhere"

[sources.ashby-teton]
kind = "ashby"
base_url = "https://api.ashbyhq.com/posting-api/job-board"
page_size = 100
min_run_interval_seconds = 3600
[sources.ashby-teton.adapter]
board = "teton"
employer_label = "Teton AI"
[sources.ashby-teton.scopes.default]
snapshot = "complete_board"
"""


def write_config(tmp_path: Path, body: str = BASE_TOML) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(body)
    return path


def test_named_scopes_and_legacy_default_merge(tmp_path: Path) -> None:
    config = load_config(write_config(tmp_path))
    freehire = config.source("freehire")
    assert freehire.provider_kind == "freehire"
    assert freehire.all_scopes()["default"] == {"cities": "Copenhagen"}
    assert freehire.all_scopes()["remote-dk"] == {"work_mode": "remote", "countries": "DK"}
    assert freehire.scope_params("remote-dk")["countries"] == "DK"
    assert freehire.min_request_interval_seconds == 0.5
    jobicy = config.source("jobicy")
    # No legacy scope table: the only named scope is not silently "default".
    assert set(jobicy.all_scopes()) == {"eu-anywhere"}
    assert jobicy.min_run_interval_seconds == 3660
    ashby = config.source("ashby-teton")
    assert ashby.adapter == {"board": "teton", "employer_label": "Teton AI"}
    assert ashby.scope_params("default") == {"snapshot": "complete_board"}


def test_unknown_scope_lists_available(tmp_path: Path) -> None:
    config = load_config(write_config(tmp_path))
    with pytest.raises(KeyError, match="remote-dk"):
        config.source("freehire").scope_params("nope")


def test_kind_defaults_to_source_key(tmp_path: Path) -> None:
    config = load_config(write_config(tmp_path))
    assert config.source("jobicy").provider_kind == "jobicy"


def test_invalid_scopes_table_rejected(tmp_path: Path) -> None:
    body = """
[database]
url = "postgresql+psycopg://u:p@127.0.0.1:5432/db"

[sources.x]
base_url = "https://x.test"
page_size = 5
scopes = "nope"
"""
    with pytest.raises(ValueError, match="scopes must be a table"):
        load_config(write_config(tmp_path, body))


def test_non_string_kind_rejected(tmp_path: Path) -> None:
    body = BASE_TOML.replace('kind = "freehire"', "kind = 3")
    with pytest.raises(ValueError, match="kind"):
        load_config(write_config(tmp_path, body))


def test_registry_resolves_kinds() -> None:
    assert isinstance(build_provider(make_source_config("freehire")), FreehireProvider)
    assert isinstance(build_provider(make_source_config("jobicy")), JobicyProvider)
    ashby_cfg = SourceConfig(
        source_key="ashby-teton",
        enabled=True,
        base_url="https://ashby.test/posting-api/job-board",
        page_size=100,
        display_name="Ashby — Teton AI",
        site_url="https://jobs.ashbyhq.com/teton",
        kind="ashby",
        adapter={"board": "teton"},
    )
    provider = build_provider(ashby_cfg)
    assert isinstance(provider, AshbyProvider)
    assert provider.source_key == "ashby-teton"


def test_registry_unknown_kind_raises() -> None:
    cfg = SourceConfig(
        source_key="mystery",
        enabled=True,
        base_url="https://mystery.test",
        page_size=5,
        display_name="Mystery",
        site_url="https://mystery.test",
        kind="no-such-kind",
    )
    with pytest.raises(ValueError, match="no adapter registered for kind 'no-such-kind'"):
        build_provider(cfg)


def test_area_defaults_to_copenhagen_area(tmp_path: Path) -> None:
    from roleradar.config import DEFAULT_AREA_MUNICIPALITIES

    config = load_config(write_config(tmp_path))
    assert config.area.municipalities == list(DEFAULT_AREA_MUNICIPALITIES)
    assert "Copenhagen" in config.area.municipalities
    # The local view is the Copenhagen area, not all of Denmark.
    assert "Denmark" not in config.area.municipalities


def test_area_municipalities_override_and_validation(tmp_path: Path) -> None:
    body = (
        BASE_TOML
        + """
[area]
municipalities = ["Copenhagen", "Lyngby"]
"""
    )
    config = load_config(write_config(tmp_path, body))
    assert config.area.municipalities == ["Copenhagen", "Lyngby"]
    bad = (
        BASE_TOML
        + """
[area]
municipalities = "Copenhagen"
"""
    )
    with pytest.raises(ValueError, match=r"area\.municipalities"):
        load_config(write_config(tmp_path, bad))


def test_m02d_operational_fields_parse(tmp_path) -> None:
    from pathlib import Path

    from roleradar.config import RetentionPolicy, canonical_url_patterns, load_config

    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text(
        """
[database]
url = "postgresql+psycopg://u:p@127.0.0.1:5432/unused"
[matching]
canonical_url_patterns = ["^https://boards\\\\.greenhouse\\\\.io/[^/]+/jobs/\\\\d+"]
[sources.himalayas]
kind = "himalayas"
enabled = true
base_url = "https://himalayas.test/api"
page_size = 20
min_run_interval_seconds = 3600
max_requests_in_window = 4
request_window_seconds = 86400
[sources.himalayas.retention]
remove_expired = true
[sources.off]
enabled = false
base_url = "https://off.test/api"
"""
    )
    cfg = load_config(Path(cfg_path))
    him = cfg.sources["himalayas"]
    assert him.min_run_interval_seconds == 3600.0
    assert him.max_requests_in_window == 4
    assert him.request_window_seconds == 86400.0
    assert him.retention == RetentionPolicy(remove_expired=True)
    assert cfg.sources["off"].retention.remove_expired is False
    assert cfg.sources["off"].max_requests_in_window == 0
    patterns = canonical_url_patterns(cfg)
    assert len(patterns) == 1 and patterns[0].match("https://boards.greenhouse.io/x/jobs/1")


def test_m02d_operational_fields_reject_invalid_values(tmp_path) -> None:
    from pathlib import Path

    from roleradar.config import load_config

    bad = tmp_path / "bad.toml"
    bad.write_text(
        """
[database]
url = "postgresql+psycopg://u:p@127.0.0.1:5432/unused"
[sources.x]
base_url = "https://x.test/api"
max_requests_in_window = -1
"""
    )
    with pytest.raises(ValueError, match="max_requests_in_window"):
        load_config(Path(bad))
    bad2 = tmp_path / "bad2.toml"
    bad2.write_text(
        """
[database]
url = "postgresql+psycopg://u:p@127.0.0.1:5432/unused"
[sources.x]
base_url = "https://x.test/api"
request_window_seconds = 0
"""
    )
    with pytest.raises(ValueError, match="request_window_seconds"):
        load_config(Path(bad2))
