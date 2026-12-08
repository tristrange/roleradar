"""M03C launchd wrapper artifacts (PR #9 review): the plist template must
render to a valid launchd plist whose KeepAlive is gated on an explicit start —
install registers the job with KeepAlive=false and RunAtLoad=false, so mere
installation never starts the scheduler and never arms a restart condition;
only `ops/scheduler.sh start` renders KeepAlive=true."""

from __future__ import annotations

import plistlib
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "ops" / "scheduler.sh"


def _render(keep_alive: str, out: Path) -> dict:
    subprocess.run(
        ["bash", str(SCRIPT), "render", keep_alive, str(out)],
        check=True,
        capture_output=True,
        cwd=REPO,
    )
    with out.open("rb") as fh:
        return plistlib.load(fh)


def test_install_render_never_auto_starts_or_restarts(tmp_path: Path) -> None:
    d = _render("false", tmp_path / "install.plist")
    assert d["Label"] == "com.roleradar.scheduler"
    assert d["RunAtLoad"] is False  # no start at load/login
    assert d["KeepAlive"] is False  # no keep-alive from mere installation
    args = d["ProgramArguments"]
    # Run from source: `uv run python -m roleradar --config <approved> schedule ...`
    # — the project is not installed into .venv ([tool.uv] package = false), so
    # the CLI is imported via the repository root that `python -m` puts on
    # sys.path. M09A.2: the job runs the SAME explicitly approved config that
    # the scheduler-approval digest was computed over, and re-verifies that
    # approval (--approval-file) before every provider dispatch.
    assert args[1:6] == ["run", "python", "-m", "roleradar", "--config"]
    assert args[6].endswith("config.toml")  # the rendered ROLERADAR_CONFIG path
    assert "schedule" in args
    assert "--tick-seconds" in args and "--max-pages" in args
    assert "--approval-file" in args
    # Persistent, unbuffered logs.
    assert d["StandardOutPath"].endswith("/roleradar/scheduler.log")
    assert d["StandardErrorPath"] == d["StandardOutPath"]
    assert d["EnvironmentVariables"]["PYTHONUNBUFFERED"] == "1"
    # No PYTHONPATH workaround: WorkingDirectory is enough for `python -m`.
    assert "PYTHONPATH" not in d["EnvironmentVariables"]
    assert d["WorkingDirectory"] == str(REPO)
    # Loopback privacy boundary: the job runs only the local CLI.
    assert "serve" not in args


def test_start_render_enables_keep_alive_only_after_explicit_start(tmp_path: Path) -> None:
    d = _render("true", tmp_path / "start.plist")
    assert d["RunAtLoad"] is False  # still no start at load/login
    assert d["KeepAlive"] is True  # crash keep-alive active only from explicit start
    assert d["Label"] == "com.roleradar.scheduler"
