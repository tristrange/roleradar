"""Module entry point: run the CLI with `uv run python -m roleradar ...` from
the repository root. The development environment does not install the project
(see `[tool.uv] package = false` in pyproject.toml), so the source tree is
imported via the working directory that `python -m` puts first on sys.path."""

from roleradar.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
