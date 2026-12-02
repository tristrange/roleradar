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

[sources.weird]
kind = "no-such-kind"
enabled = true
base_url = "https://weird.test/api"
page_size = 5
[sources.weird.scopes.default]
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


def test_unknown_provider_kind_exits_2_without_traceback(tmp_path: Path, capsys) -> None:
    # An enabled source with an unregistered kind is a configuration error:
    # exit 2 with a clear message, not an uncaught ValueError traceback.
    assert main(["--config", str(write_config(tmp_path)), "ingest", "--source", "weird"]) == 2
    captured = capsys.readouterr()
    assert "no adapter registered for kind 'no-such-kind'" in captured.err
    assert "Traceback" not in captured.err
