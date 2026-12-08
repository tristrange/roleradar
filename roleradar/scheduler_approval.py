"""M09A.2 scheduler authorization record (ADR 0009, brief 09a.2).

The launchd scheduler (`com.roleradar.scheduler`) is a SEPARATE, explicit
authorization. Before any provider dispatch after login, restart, or a
material config change, the running scheduler re-checks a local approval
record: a non-secret SHA-256 digest of the approved scheduler policy and
deployment config (the config file bytes plus the rendered tick/page budget
and the launchd label). A missing, revoked, or mismatched approval fails
closed — zero provider requests.

The approval file lives outside the checkout in an owner-readable location
(default `~/.config/roleradar/scheduler-approval.json`, mode 0600) and stores
only the digest, a timestamp, and an optional note — never config content,
credentials, or provider data. `ops/scheduler.sh approve|revoke|verify` drive
this module through the `roleradar schedule-approval` CLI so the digest is
computed identically on both sides.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

APPROVAL_FORMAT_VERSION = 1
SCHEDULER_LABEL = "com.roleradar.scheduler"


@dataclass(frozen=True)
class ApprovalRecord:
    """One recorded scheduler approval: a non-secret digest plus metadata."""

    digest: str
    created_at: str
    note: str = ""


def file_digest(path: Path) -> str:
    """SHA-256 of a file's bytes (the config file itself is never stored)."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def approval_digest(
    *,
    config_path: Path,
    tick_seconds: float,
    max_pages: int,
    label: str = SCHEDULER_LABEL,
) -> str:
    """The non-secret digest of the approved scheduler policy + deployment
    config: config file bytes, tick/page budget, and launchd label."""
    payload = {
        "v": APPROVAL_FORMAT_VERSION,
        "label": label,
        "config_sha256": file_digest(config_path),
        "tick_seconds": float(tick_seconds),
        "max_pages": int(max_pages),
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def write_approval(path: Path, digest: str, note: str = "") -> ApprovalRecord:
    """Write the approval record atomically with owner-only permissions."""
    record = ApprovalRecord(
        digest=digest,
        created_at=datetime.now(UTC).isoformat(),
        note=note,
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(record.__dict__ | {"v": APPROVAL_FORMAT_VERSION}, indent=2) + "\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    os.chmod(path, 0o600)
    return record


def read_approval(path: Path) -> ApprovalRecord | None:
    """Read the approval record; None when missing or unreadable/invalid."""
    try:
        raw = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not isinstance(raw, dict) or raw.get("v") != APPROVAL_FORMAT_VERSION:
        return None
    digest = raw.get("digest")
    created_at = raw.get("created_at")
    if not isinstance(digest, str) or not digest or not isinstance(created_at, str):
        return None
    note = raw.get("note", "")
    return ApprovalRecord(
        digest=digest, created_at=created_at, note=note if isinstance(note, str) else ""
    )


def revoke_approval(path: Path) -> bool:
    """Remove the approval record (revoke). Returns True when one existed."""
    try:
        path.unlink()
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return False


def verify_approval(path: Path, expected_digest: str) -> tuple[bool, str]:
    """Fail-closed verification: (ok, reason)."""
    record = read_approval(path)
    if record is None:
        return False, "missing or unreadable approval record"
    if record.digest != expected_digest:
        return False, "approval digest does not match the current scheduler config"
    return True, "ok"


__all__ = [
    "APPROVAL_FORMAT_VERSION",
    "SCHEDULER_LABEL",
    "ApprovalRecord",
    "approval_digest",
    "file_digest",
    "read_approval",
    "revoke_approval",
    "verify_approval",
    "write_approval",
]
