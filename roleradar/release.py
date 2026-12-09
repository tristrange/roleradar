"""Release identifier for M09A.2 operation (ADR 0009).

The package version alone is not a sufficient release identifier: M09B must
detect frontend updates even when `pyproject.toml` keeps the same version. The
identifier therefore combines the package version with a short digest of the
served frontend build (the content-hashed `frontend/dist` tree), computed by
ONE implementation shared by the API (`/ready`), the web wrapper (managed
release record) and `ops/host.sh update` (readiness attribution):

    <version>+<assets digest, 8 hex>

When no built frontend exists the identifier is just the version, so tests and
unserved checkouts keep the plain form. Non-secret by construction: it is a
content digest, never a path, hostname or credential.
"""

from __future__ import annotations

import argparse
import hashlib
import tomllib
from pathlib import Path

ASSETS_DIR = "frontend/dist"
MAX_ASSET_FILES = 2000


def assets_digest(static_dir: Path | None) -> str | None:
    """Short SHA-256 over the sorted (relpath, content hash) of the served
    build tree. None when the directory does not exist (nothing served)."""
    if static_dir is None or not static_dir.is_dir():
        return None
    h = hashlib.sha256()
    files = sorted(p for p in static_dir.rglob("*") if p.is_file())[:MAX_ASSET_FILES]
    for p in files:
        h.update(p.relative_to(static_dir).as_posix().encode())
        h.update(b"\0")
        with p.open("rb") as fh:
            h.update(hashlib.sha256(fh.read()).digest())
    return h.hexdigest()[:8]


def package_version(release_dir: Path) -> str:
    with (release_dir / "pyproject.toml").open("rb") as fh:
        return str(tomllib.load(fh)["project"]["version"])


def release_id(version: str, static_dir: Path | None) -> str:
    """The non-secret release identifier reported by `/ready` and recorded by
    the wrapper: `<version>+<assets8>` when a build is served, else version."""
    digest = assets_digest(static_dir)
    if digest is None:
        return version
    return f"{version}+{digest}"


def release_id_for_dir(release_dir: Path) -> str:
    return release_id(package_version(release_dir), release_dir / ASSETS_DIR)


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="python -m roleradar.release",
        description="Print the non-secret release identifier for a release dir.",
    )
    parser.add_argument("--release-dir", required=True, type=Path)
    args = parser.parse_args()
    print(release_id_for_dir(args.release_dir))


if __name__ == "__main__":
    main()
