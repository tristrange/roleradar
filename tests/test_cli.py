"""CLI exit-code surface for ingest (no database or network needed for these paths)."""

from __future__ import annotations

from pathlib import Path

from roleradar.cli import main

CONFIG = """
[database]
url = "postgresql+psycopg://u:p@127.0.0.1:5432/unused"

[sources.freehire]
kind = "freehire"
base_url = "https://freehire.test/api"
page_size = 5
[sources.freehire.scopes.default]
q = "software"

[sources.off]
kind = "freehire"
enabled = false
base_url = "https://off.test/api"
page_size = 5
[sources.off.scopes.default]
q = "x"
"""


def write_config(tmp_path: Path) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(CONFIG)
    return path


def test_unknown_source_exits_2(tmp_path: Path) -> None:
    assert main(["--config", str(write_config(tmp_path)), "ingest", "--source", "ghost"]) == 2


def test_disabled_source_exits_2_without_requests(tmp_path: Path) -> None:
    assert main(["--config", str(write_config(tmp_path)), "ingest", "--source", "off"]) == 2


def test_unknown_scope_exits_2(tmp_path: Path) -> None:
    assert (
        main(
            [
                "--config",
                str(write_config(tmp_path)),
                "ingest",
                "--source",
                "freehire",
                "--scope",
                "nope",
            ]
        )
        == 2
    )
