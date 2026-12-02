# Milestone 01 completion report — 2026-12-02

Implementer: Mistral (implementation owner per AGENTS.md). Reviewer: Codex.

## 1. Branch, head, setup and verification commands, exact results

- Branch: `feat/m01-ingest-and-inspect` (from `main` @ `429ecb8`).
- Implementation commit: `42dc91e8b4ae859404706536300b89c8dc51a0c0`; this report
  is committed on top of it, plus an empty index-nudge commit and its revert (the
  PR diff is identical to the report commit `51573dd`).
- Not merged into `main`.

Setup (all run from the repository root on the development Mac):

```sh
uv sync --locked                       # CPython 3.13.15, 44 locked packages
docker compose up -d db                # postgres:17, bound to 127.0.0.1:5432
uv run alembic upgrade head            # applies 0001_initial
uv run alembic upgrade head            # no-op at head (idempotent)
```

Verification (exact results, 2026-12-02 UTC):

| Check | Command | Result |
| --- | --- | --- |
| Format | `uv run ruff format --check` | 36 files already formatted |
| Lint | `uv run ruff check` | All checks passed |
| Types | `uv run mypy` | Success: no issues found in 19 source files (strict) |
| Tests | `uv run pytest` | 46 passed in ~0.6s (mocked providers, disposable PostgreSQL `roleradar_test`, no external calls) |
| Clean DB | drop/create `roleradar_clean`, `alembic upgrade head` twice, `alembic current` | `0001_initial (head)`; second upgrade a no-op |
| CI config | `.github/workflows/ci.yml` | Same Python 3.13 + PostgreSQL 17 service; runs format/lint/mypy, creates `roleradar_test`, upgrades twice, runs pytest. Not yet executed on GitHub (branch not pushed). |

Test database setup used for the suite:

```sh
docker compose exec db psql -U roleradar -d postgres -c "CREATE DATABASE roleradar_test"
ROLERADAR_TEST_DATABASE_URL=postgresql+psycopg://roleradar:roleradar@127.0.0.1:5432/roleradar_test uv run alembic upgrade head
uv run pytest
```

## 2. Bounded live runs (real providers, local database only)

Terms/access rechecked first on 2026-12-02 UTC: `https://freehire.me/terms` 200,
`https://freehire.me/docs/api` 200, `https://jobicy.com/jobs-rss-feed` 200.
Commands exactly as in the brief:

```sh
uv run roleradar ingest --source freehire --max-pages 2 --page-size 5
uv run roleradar ingest --source jobicy --max-pages 2 --page-size 5
uv run roleradar serve   # then the curl checks below
```

| Run | Source | Scope | Pages committed | Requests | Rows seen | Rejected | Inserted | Updated | Retries | Outcome / stop | Elapsed |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | freehire | `cities=Copenhagen&q=software&work_mode=onsite,hybrid&source_type=ats,company&sort=posted_at&order=desc`, offsets 0,5, limit 5 | 2 | 2 | 10 | 0 | 10 | 0 | 0 | completed / max_pages | 452 ms |
| 2 | jobicy | `geo=denmark&industry=engineering`, count 5, one `nextCursor` follow | 2 | 2 | 10 | 0 | 10 | 0 | 0 | completed / max_pages | 1161 ms (includes the enforced 1 s gap) |
| 3 | freehire replay of run 1 | same | 2 | 2 | 10 | 0 | 0 | 10 | 0 | completed / max_pages | 324 ms |
| 4 | jobicy replay of run 2 | same | 2 | 2 | 10 | 0 | 0 | 10 | 0 | completed / max_pages | 1131 ms |

All pages HTTP 200; no 429, no `Retry-After`, no provider limit encountered
(Freehire guest limit 300 req/min/IP and Jobicy 30 req/s + one pass/hour were
not approached; 4 requests per provider in total, retries counted as requests).

Aggregate location observations (from the local database, counts only):

- freehire (10 occurrences): work mode 9 onsite / 1 hybrid / 0 remote; 8 of 10
  displayed locations contain "Copenhagen" (the rest are out-of-area rows, as
  the register already noted for city filters); 4 distinct geography-evidence
  strings; 10 with `posted_at`, 0 with expiry; 0 verified.
- jobicy (10 occurrences): work mode 10 remote (feed-level claim of the
  remote-jobs endpoint); raw `jobGeo` category strings preserved per row (4
  distinct values, e.g. Europe/EMEA/Anywhere-class labels); 10 with `pubDate`,
  10 with `expiryDate`; 0 verified; `denmark_eligibility=unknown` on all rows
  (the `geo=denmark` filter is a discovery signal only).

API inspection over the live sample (`uv run roleradar serve`, loopback):

```sh
curl -fsS 'http://127.0.0.1:8000/jobs?source=freehire&limit=5'   # total 10, attribution + links per occurrence
curl -fsS 'http://127.0.0.1:8000/jobs?source=jobicy&limit=5'     # total 10
curl -fsS 'http://127.0.0.1:8000/ingestion-runs?limit=5'         # runs 1-4 as above
curl 'http://127.0.0.1:8000/jobs/9999'                           # 404
curl 'http://127.0.0.1:8000/jobs?limit=500'                      # 422
```

Each job response carries provider credit (`Freehire`/`https://freehire.me`,
`Jobicy`/`https://jobicy.com`) as data, the original listing/apply links,
`last_verified_at=null`, `denmark_eligibility=unknown` separate from
`work_mode`, raw `geography_text`, and `provider_expiry_elapsed` distinct from
observation times.

## 3. Acceptance criteria

| Criterion | Status | Evidence |
| --- | --- | --- |
| Fresh install | Met | `uv sync --locked` + `docker compose up -d db` + `alembic upgrade head` on a clean database; second upgrade no-op; `0001_initial (head)`. |
| Live data | Met | Runs 1-2 persisted 10 uniquely identified real vacancies per source (see table); location evidence aggregated above; both providers reachable after recheck. |
| Replay | Met | Deterministic: `test_replay_*` run each two-page synthetic source twice — second run inserts 0, stable IDs and first observations, changed title/links update only the expected occurrence. Live: runs 3-4 inserted 0 / updated 10. |
| Identity | Met | `test_same_external_id_across_two_sources_is_two_occurrences`, `test_same_id_across_two_scopes_on_one_source_is_one_occurrence`, `test_same_title_distinct_ids_are_separate_vacancies`. |
| Failure and concurrency | Met | Tests: 429+`Retry-After` retried, timeout retry exhaustion, malformed rows (partial), invalid envelope (failed), repeated cursor, second invocation under the lock (`LockBusyError`), stale `running` run reconciled to `failed/interrupted`, page-one success + page-two failure = partial with page one preserved and no closure asserted, run budget stops retries, page rollback via transaction per page. |
| Inspection | Met | `tests/test_api.py`: three routes, stable `id desc` ordering, source filter, `limit` 1..100 / `offset` >= 0 (422 outside), 404 unknown id, attribution and source-specific links, nullable timestamps, work mode vs eligibility, `provider_expiry_elapsed`. |
| Offline checks | Met locally | ruff format/check, mypy strict, 46 pytest, all against PostgreSQL 17; CI workflow mirrors this (execution on GitHub pending push). |
| Safe changes | Met | `git diff` contains no live provider payloads (fixtures are synthetic, marked `synthetic-*`), no secrets, no local DB files; `config.toml`/`.env` git-ignored; disabled source makes zero requests (tested); server startup makes no network calls. |

Mocked vs live: everything under `uv run pytest` and the fixtures is synthetic
and mocked; the only live results are the four bounded runs in section 2.

## 4. Owned decisions, deviations, and questions for review

- Package layout is flat (`roleradar/`, not `src/roleradar/`) so `uv run`,
  Alembic (`prepend_sys_path`), and pytest resolve the package without relying
  on the editable-install `.pth` (see the macOS note in DEVELOPMENT.md).
- Enums are stored as lowercase-value VARCHARs (`native_enum=False`,
  `create_constraint=False`) rather than PostgreSQL enum types, keeping the
  schema portable across database majors.
- Jobicy work mode is recorded as `remote` from the feed's nature (the endpoint
  is Jobicy's remote-jobs API); per-listing work mode is not stated by the
  provider, and `geo=denmark` is not treated as eligibility. Flag if you want
  it `unknown` instead.
- Freehire `engagement[0]` is mapped to `employment_type` when present; the
  live sample had empty `engagement`, so `employment_type` was null there.
- Freehire `closed_at` is not processed in M01 (no closure signals are acted
  on); provider `created_at`/`last_seen_at` are intentionally not persisted.
- `provider_expiry_elapsed` is a computed response field (elapsed provider
  expiry), kept separate from observation times; no closure is inferred.
- Run records store scope as JSONB (search params + page bounds), per the
  brief's "filters and pagination are run data".
- One environment note (not a code issue): on this Mac, uv marks its editable
  `.pth` `UF_HIDDEN` and CPython 3.13.15 skips hidden `.pth` files; workaround
  documented in DEVELOPMENT.md. Linux CI is unaffected.
- Open question for review: none blocking. Possible follow-ups: whether
  `listing_url` should be populated for Freehare when `url` is empty (currently
  null and only the provider redirect `apply_url` is kept, per the register),
  and whether to persist provider `closed_at` as a claim for M03.

## Addendum — PR #2 review fixes (2026-12-02, after Codex review of `51573dd`)

All five P2 findings were fixed; the suite grew from 46 to 56 tests
(`56 passed`; ruff format/check and mypy strict still clean):

1. **Mixed pages are partial.** A run with `rows_rejected > 0` now finalizes as
   `partial` (failure summary `rows_rejected:<n>`, counts only) and the CLI
   exits nonzero, while valid observations stay committed.
   `test_mixed_page_persists_valid_rows_and_marks_partial` updated accordingly.
2. **Page-write failures finalize the run.** A database error during a page
   commit rolls back that page, and the run is still finalized (`partial` if
   earlier pages committed, else `failed`) with the sanitized summary
   `page_write_failed` instead of being left `running`.
   New `test_page_write_failure_finalizes_run_as_partial`.
3. **Freehire ignored scope parameters fail the page.** If
   `meta.ignored_params` contains any configured scope parameter (e.g.
   `source_type`), the page raises `InvalidResponseError` instead of being
   persisted as an observation of the requested scope. New fixture
   `ignored_scope_param.json` plus tests for the ignored and tolerated cases.
4. **Date-only parser is total.** Invalid calendar dates (e.g. `2026-02-30`)
   return `None` like other unparseable values instead of raising.
   New `tests/test_parsing.py`.
5. **Each request is bounded by the remaining run budget.** Before every
   attempt the runner checks the deadline and sets the client timeout to
   `min(read_timeout, remaining)`, so a late transient failure cannot start a
   full-timeout request past the budget. New
   `test_each_request_is_bounded_by_remaining_run_budget` asserts the observed
   per-request timeouts (15s then 10s against a 20s budget) and that no third
   request is made.
