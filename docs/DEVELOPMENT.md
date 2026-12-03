# Development

Milestone 01 is implemented: one Python package (`roleradar/`) run by uv, a
loopback-only PostgreSQL 17 via Docker Compose, an ingestion CLI, and a
read-only FastAPI inspection API. CI (`.github/workflows/ci.yml`) runs the
same Python 3.13 and PostgreSQL 17 as local.

## Run locally

1. Install uv and a Docker engine with Compose.
2. Run `uv sync --locked` from the repository root. This pins Python 3.13
   (`.python-version`) and creates `.venv/` with the locked dependencies.
3. Run `docker compose up -d db`. The database binds to `127.0.0.1:5432` only.
4. Configuration comes from `config.toml` (git-ignored; copy
   `config.example.toml`) or `ROLERADAR_CONFIG`; the database URL can be
   overridden with `ROLERADAR_DATABASE_URL`.
5. Run `uv run alembic upgrade head`. Running it again at head is a no-op.
6. Run the two bounded live commands from
   [the milestone](milestones/01-ingest-and-inspect.md#implementation-sequence):

   ```sh
   uv run roleradar ingest --source freehire --max-pages 2 --page-size 5
   uv run roleradar ingest --source jobicy --max-pages 2 --page-size 5
   ```

   M02A adds named search scopes (`--scope NAME`, default `default`; scopes are
   `[sources.<key>.scopes.<name>]` tables in the config) and board sources:

   ```sh
   uv run roleradar ingest --source freehire --scope remote-dk --max-pages 2 --page-size 10
   uv run roleradar ingest --source ashby-teton --max-pages 2
   ```

   Ingest exit codes: `0` completed, `1` partial or failed (earlier committed
   pages are preserved), `2` disabled, unknown source/scope, unregistered
   provider `kind`, or other usage/config error (zero requests), `3` another
   ingestion run holds the database lock, `4` the source's
   `min_run_interval_seconds` cadence has not elapsed (zero requests;
   enforced per source across ALL scopes, e.g. Jobicy's one pass per hour).

   M02C adds broad sources and catalog maintenance commands:

   ```sh
   uv run roleradar ingest --source himalayas --max-pages 2   # hourly cadence
   uv run roleradar ingest --source remotive --max-pages 1    # ≤4 req/day cadence
   uv run roleradar reconcile-matches [--dry-run]   # deterministic, reversible
                                                     # cross-source matching pass
                                                     # over the whole catalog (no network)
   uv run roleradar probe-mcp --source careersdenmark --max-pages 2
                                                     # scripted no-LLM MCP lookup
                                                     # (lookup-only; persists nothing)
   ```

   Enabled sources in `config.example.toml`: freehire, jobicy, ashby-teton,
   ashby-pandektes (M02A) plus himalayas, arbeitnow, remotive, remoteok,
   weworkremotely (M02C, all keyless, source-level cadence in config).
   jobdanmark, jobbank and careersdenmark ship `enabled = false`
   (disabled-pending-approval / lookup-only per
   [SOURCES.md](SOURCES.md)): a disabled source makes zero requests (exit 2).
   Migration `0002_identity_and_geo` adds the `vacancy_matches` table,
   structured geography-evidence columns and the per-source `authority_tier`
   column; apply it to an existing catalog with `uv run alembic upgrade head`
   (verified on the M02A catalog and on a clean database, run twice).
7. Run `uv run roleradar serve`. Query the loopback API at
   `http://127.0.0.1:8000/jobs` or open `http://127.0.0.1:8000/docs` for the
   OpenAPI UI. The API makes no network calls on startup and never ingests.

## Inspection dashboard (M02B)

The `frontend/` directory is a minimal React + TypeScript + Vite app that
browses the local catalog through the JSON API only (Local / Remote / All
views, search, source and work-mode filters, pagination, job detail with
attribution links, catalog/source counts, recent ingestion runs). It has no
backend of its own and keeps the loopback-only boundary.

```sh
cd frontend
npm ci            # install the locked dependencies (Node.js >= 22)
npm run dev       # dev server on http://127.0.0.1:5173, proxies the API to
                  # http://127.0.0.1:8000 (override with ROLERADAR_API_TARGET)
npm test          # vitest + Testing Library interaction tests (synthetic data)
npm run typecheck # tsc --noEmit
npm run build     # production build into frontend/dist/
```

To serve the built dashboard from the API process (single loopback origin):

```sh
cd frontend && npm run build && cd ..
uv run roleradar serve   # dashboard at http://127.0.0.1:8000/, API routes
                          # (/jobs, /catalog/summary, /ingestion-runs, /docs)
                          # keep precedence; without frontend/dist the API is
                          # served alone (--static-dir DIR to override)
```

`GET /jobs` accepts bounded filters used by the dashboard: `q` (1-100 chars,
case-insensitive literal substring over title, employer, location and
geography), `work_mode` (enum), `eligibility` (`eligible`/`ineligible`/
`unknown`, M02C), `view` (`local` = onsite/hybrid with location evidence in
the configured `[area]` municipality list, `remote` = remote AND not
classified ineligible by explicit source restrictions, `all`), plus
`source`, `limit` (1-100) and `offset`. Pagination applies to unique vacancy
ids before limit/offset (multi-occurrence vacancies never duplicate a page).
`GET /catalog/summary` returns catalog and per-source counts, eligibility
counts, the configured area list, and the outside-area vs unresolved split
(`local_outside_area` / `local_unresolved_area`).

Keep account credentials and local settings out of version control. Bind the
database and API to loopback. Keep live sample data in the local database. To
remove sample data, drop and recreate the database
(`docker compose exec db psql -U roleradar -d postgres -c "DROP DATABASE roleradar" -c "CREATE DATABASE roleradar"`)
and re-run `uv run alembic upgrade head`.

## Verify a change

```sh
uv run ruff format --check
uv run ruff check
uv run mypy
uv run pytest
cd frontend && npm run typecheck && npm test && npm run build
```

Tests run against a disposable PostgreSQL database configured with
`ROLERADAR_TEST_DATABASE_URL` (default
`postgresql+psycopg://roleradar:roleradar@127.0.0.1:5432/roleradar_test`).
Create it once and apply migrations before the suite:

```sh
docker compose exec db psql -U roleradar -d postgres -c "CREATE DATABASE roleradar_test"
ROLERADAR_TEST_DATABASE_URL=postgresql+psycopg://roleradar:roleradar@127.0.0.1:5432/roleradar_test \
  uv run alembic upgrade head
uv run pytest
```

The suite uses synthetic fixtures and mocked HTTP; it makes no external
provider calls. CI repeats all of the above on PostgreSQL 17, including
applying the migration twice on a clean database.

Run the live probe explicitly when verifying provider availability, schema,
filters, authentication, rate behavior, or costs. Record request shape, scope,
outcome, and safe counts in the source register. Respect the provider's
request and retention rules.

Review public PR text, screenshots, and CI logs and artifacts for live
provider content, secrets, and personal data. Use synthetic records in
examples and screenshots. Report live checks with request shapes, aggregate
counts, and sanitized failures. [GitHub repository visibility](https://docs.github.com/en/repositories/managing-your-repositorys-settings/managing-repository-settings/visibility).

## macOS note: uv editable installs and CPython 3.13.15+

On this Mac, uv marks its editable-install `.pth` file with the macOS
`UF_HIDDEN` flag, and recent CPython 3.13 point releases skip hidden `.pth`
files in `site.py`. The symptom is `ModuleNotFoundError: No module named
'roleradar'` from `uv run roleradar ...` after uv reinstalls the project.
Workarounds: `chflags nohidden .venv/lib/python3.13/site-packages/_editable_impl_roleradar.pth`
after `uv sync`, or prefix commands with `PYTHONPATH=$PWD`. Linux CI is
unaffected.

## Hand a milestone back

Branch from the reviewed base and keep changes scoped to the milestone. Run
the brief's acceptance checks and add a dated completion report next to the
brief. Include exact commands, test results, safe live counts, and outstanding
dependencies. Preserve local databases and existing workspace changes. Use
the [agent instructions](../AGENTS.md) to route architecture and scope
decisions.
