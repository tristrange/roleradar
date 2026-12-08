"""M09A.2 scheduler authorization tests (ADR 0009, brief 09a.2).

The launchd scheduler has a SEPARATE, explicit authorization: a local
non-secret digest of the approved config + tick/page budget, stored outside
the checkout (mode 0600). `schedule --approval-file` re-verifies it before
the first pass and before EVERY pass; a missing, revoked, or mismatched
approval fails closed (exit 2) with zero provider dispatch. Synthetic data
and mocked transports only.
"""

from __future__ import annotations

import stat
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from roleradar.cli import main
from roleradar.config import HttpBudgets
from roleradar.ingestion.scheduler import run_schedule
from roleradar.scheduler_approval import (
    approval_digest,
    read_approval,
    revoke_approval,
    verify_approval,
    write_approval,
)
from tests.conftest import TEST_DATABASE_URL, FakeClock
from tests.test_operational import MC, fh_config, make_config, two_host_transport

NOW0 = datetime(2026, 12, 8, 12, 0, 0, tzinfo=UTC)


def _write_config(tmp_path: Path, body: str = "") -> Path:
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        "[database]\n"
        f'url = "{TEST_DATABASE_URL}"\n'
        "\n[api]\n"
        'host = "127.0.0.1"\n'
        "port = 8000\n"
        "\n[sources.freehire]\n"
        "enabled = false\n"
        'base_url = "https://freehire.test/api/v1/jobs/search"\n'
        "page_size = 5\n"
        'display_name = "Freehire"\n'
        'site_url = "https://freehire.test"\n'
        "\n"
        f"{body}\n"
    )
    return cfg


# ---------------------------------------------------------------------------
# Digest + record primitives
# ---------------------------------------------------------------------------


def test_approval_digest_is_stable_and_config_sensitive(tmp_path: Path) -> None:
    cfg = _write_config(tmp_path)
    d1 = approval_digest(config_path=cfg, tick_seconds=300.0, max_pages=2)
    d2 = approval_digest(config_path=cfg, tick_seconds=300.0, max_pages=2)
    assert d1 == d2 and len(d1) == 64
    # a material config change changes the digest
    cfg.write_text(cfg.read_text() + "\n# edited\n")
    assert approval_digest(config_path=cfg, tick_seconds=300.0, max_pages=2) != d1
    # a different tick/page budget changes the digest
    assert approval_digest(config_path=cfg, tick_seconds=60.0, max_pages=2) != d1
    assert approval_digest(config_path=cfg, tick_seconds=300.0, max_pages=1) != d1


def test_approval_record_roundtrip_permissions_and_fail_closed(tmp_path: Path) -> None:
    cfg = _write_config(tmp_path)
    digest = approval_digest(config_path=cfg, tick_seconds=300.0, max_pages=2)
    record_path = tmp_path / "state" / "scheduler-approval.json"
    write_approval(record_path, digest, note="synthetic approval")
    # owner-only permissions, outside the checkout
    assert stat.S_IMODE(record_path.stat().st_mode) == 0o600
    record = read_approval(record_path)
    assert record is not None and record.digest == digest
    assert verify_approval(record_path, digest) == (True, "ok")
    # mismatch fails closed
    ok, reason = verify_approval(record_path, "0" * 64)
    assert not ok and "does not match" in reason
    # missing file fails closed
    missing = tmp_path / "nope.json"
    ok, reason = verify_approval(missing, digest)
    assert not ok and "missing" in reason
    # tampered / invalid JSON fails closed
    record_path.write_text("{not json")
    assert read_approval(record_path) is None
    ok, _ = verify_approval(record_path, digest)
    assert not ok
    # the record stores only the digest + metadata, never config content
    raw = record_path.read_text()
    assert "freehire.test" not in raw and "roleradar" not in raw
    # revoke removes it
    assert revoke_approval(record_path) is True
    assert not record_path.exists()
    ok, reason = verify_approval(record_path, digest)
    assert not ok and "missing" in reason


# ---------------------------------------------------------------------------
# CLI: schedule-approval approve / verify / revoke / status
# ---------------------------------------------------------------------------


def test_schedule_approval_cli_roundtrip_and_config_drift(tmp_path: Path) -> None:
    cfg = _write_config(tmp_path)
    appr = tmp_path / "scheduler-approval.json"
    assert (
        main(
            [
                "--config",
                str(cfg),
                "schedule-approval",
                "approve",
                "--file",
                str(appr),
                "--tick-seconds",
                "300",
                "--max-pages",
                "2",
                "--note",
                "synthetic",
            ]
        )
        == 0
    )
    assert (
        main(
            [
                "--config",
                str(cfg),
                "schedule-approval",
                "verify",
                "--file",
                str(appr),
                "--tick-seconds",
                "300",
                "--max-pages",
                "2",
            ]
        )
        == 0
    )
    # a material config change makes the approval stale (fails closed)
    cfg.write_text(cfg.read_text() + "\n# drift\n")
    assert (
        main(
            [
                "--config",
                str(cfg),
                "schedule-approval",
                "verify",
                "--file",
                str(appr),
                "--tick-seconds",
                "300",
                "--max-pages",
                "2",
            ]
        )
        == 1
    )
    # a different approved budget does not match either
    assert (
        main(
            [
                "--config",
                str(cfg),
                "schedule-approval",
                "verify",
                "--file",
                str(appr),
                "--tick-seconds",
                "60",
                "--max-pages",
                "2",
            ]
        )
        == 1
    )
    # revoke: verify then fails, status reports the missing record
    assert main(["--config", str(cfg), "schedule-approval", "revoke", "--file", str(appr)]) == 0
    assert not appr.exists()
    assert (
        main(
            [
                "--config",
                str(cfg),
                "schedule-approval",
                "verify",
                "--file",
                str(appr),
                "--tick-seconds",
                "300",
                "--max-pages",
                "2",
            ]
        )
        == 1
    )
    assert main(["--config", str(cfg), "schedule-approval", "status", "--file", str(appr)]) == 1


# ---------------------------------------------------------------------------
# run_schedule fail-closed gate (mocked transport, disposable DB)
# ---------------------------------------------------------------------------


def _schedule_kwargs(clock: FakeClock, transport, lines: list[str]) -> dict:
    return {
        "tick_seconds": 10.0,
        "max_pages": 1,
        "max_ticks": 2,
        "matching": MC,
        "source_tiers": {},
        "sleep": clock.sleep,
        "monotonic": clock.monotonic,
        "now": lambda: NOW0,
        "client_factory": lambda **kwargs: httpx.Client(transport=transport, **kwargs),
        "log": lines.append,
    }


def test_schedule_dispatches_only_with_valid_approval(
    engine: Engine, http_budgets: HttpBudgets, session_factory: sessionmaker, tmp_path: Path
) -> None:
    cfg = _write_config(tmp_path)
    appr = tmp_path / "approval.json"
    digest = approval_digest(config_path=cfg, tick_seconds=10.0, max_pages=1)
    write_approval(appr, digest)
    requests: list[httpx.Request] = []
    transport = two_host_transport(requests)
    config = make_config({"freehire": fh_config()}, http_budgets)
    clock = FakeClock()
    lines: list[str] = []

    def check() -> tuple[bool, str]:
        return verify_approval(
            appr, approval_digest(config_path=cfg, tick_seconds=10.0, max_pages=1)
        )

    code = run_schedule(
        engine,
        http_budgets,
        config,
        approval_check=check,
        **_schedule_kwargs(clock, transport, lines),
    )
    assert code == 0
    assert len(requests) > 0  # approval valid: dispatch happened

    # revoke: the very next run fails closed BEFORE any dispatch
    revoke_approval(appr)
    requests.clear()
    lines.clear()
    code = run_schedule(
        engine,
        http_budgets,
        config,
        approval_check=check,
        **_schedule_kwargs(FakeClock(), transport, lines),
    )
    assert code == 2
    assert requests == []
    assert any("REFUSING provider dispatch" in line for line in lines)


def test_schedule_rechecks_approval_before_every_pass(
    engine: Engine, http_budgets: HttpBudgets, session_factory: sessionmaker, tmp_path: Path
) -> None:
    cfg = _write_config(tmp_path)
    appr = tmp_path / "approval.json"
    digest = approval_digest(config_path=cfg, tick_seconds=10.0, max_pages=1)
    write_approval(appr, digest)
    requests: list[httpx.Request] = []
    transport = two_host_transport(requests)
    config = make_config({"freehire": fh_config()}, http_budgets)
    lines: list[str] = []
    calls = {"n": 0}

    def check() -> tuple[bool, str]:
        calls["n"] += 1
        if calls["n"] >= 3:
            # pre-loop check (1) and tick-1 check (2) passed; simulate a
            # material config change / revocation before tick 2
            return False, "approval digest does not match the current scheduler config"
        return True, "ok"

    code = run_schedule(
        engine,
        http_budgets,
        config,
        approval_check=check,
        **_schedule_kwargs(FakeClock(), transport, lines),
    )
    assert code == 2
    # exactly one pass dispatched (first tick); the second tick was refused
    assert len(requests) == 1
    assert any("REFUSING provider dispatch" in line for line in lines)


def test_approval_is_bound_to_the_loaded_config_not_disk(
    engine: Engine, http_budgets: HttpBudgets, session_factory: sessionmaker, tmp_path: Path
) -> None:
    # P2 fix: if the owner edits the config and re-approves it on disk before
    # the next tick, the running scheduler (still executing the startup config)
    # must refuse — the approval check is bound to the digest captured at
    # process start, and disk drift fails closed.
    cfg = _write_config(tmp_path)
    appr = tmp_path / "approval.json"
    startup = approval_digest(config_path=cfg, tick_seconds=10.0, max_pages=1)
    write_approval(appr, startup)
    requests: list[httpx.Request] = []
    transport = two_host_transport(requests)
    config = make_config({"freehire": fh_config()}, http_budgets)
    lines: list[str] = []
    calls = {"n": 0}

    def check() -> tuple[bool, str]:
        calls["n"] += 1
        if calls["n"] >= 3:
            # mid-run: edit the config and record a NEW approval matching it
            cfg.write_text(cfg.read_text() + "\n# edited and re-approved mid-run\n")
            write_approval(appr, approval_digest(config_path=cfg, tick_seconds=10.0, max_pages=1))
            current = approval_digest(config_path=cfg, tick_seconds=10.0, max_pages=1)
            if current != startup:
                return False, "config file changed since scheduler startup; restart required"
        return verify_approval(appr, startup)

    code = run_schedule(
        engine,
        http_budgets,
        config,
        approval_check=check,
        **_schedule_kwargs(FakeClock(), transport, lines),
    )
    assert code == 2
    # exactly one pass dispatched (tick 1); tick 2 was refused on disk drift
    # even though the on-disk approval was re-recorded to match the new file
    assert len(requests) == 1
    assert any("REFUSING provider dispatch" in line for line in lines)


def test_schedule_cli_with_approval_file(
    engine: Engine, session_factory: sessionmaker, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The CLI path: all sources disabled, so a valid approval runs a pass with
    # zero provider requests; a missing/revoked approval exits 2 before any.
    monkeypatch.setenv("ROLERADAR_DATABASE_URL", TEST_DATABASE_URL)
    cfg = _write_config(tmp_path)
    appr = tmp_path / "approval.json"
    # valid approval for the CLI defaults (tick 300, pages 2)
    write_approval(appr, approval_digest(config_path=cfg, tick_seconds=300.0, max_pages=2))
    assert (
        main(["--config", str(cfg), "schedule", "--max-ticks", "1", "--approval-file", str(appr)])
        == 0
    )
    # missing approval: fails closed with exit 2, no pass at all
    revoke_approval(appr)
    assert (
        main(["--config", str(cfg), "schedule", "--max-ticks", "1", "--approval-file", str(appr)])
        == 2
    )
    # mismatched budget (approval recorded for other tick/pages): exit 2
    write_approval(appr, approval_digest(config_path=cfg, tick_seconds=60.0, max_pages=2))
    assert (
        main(["--config", str(cfg), "schedule", "--max-ticks", "1", "--approval-file", str(appr)])
        == 2
    )
