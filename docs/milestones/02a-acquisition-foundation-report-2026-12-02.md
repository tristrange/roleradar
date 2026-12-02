# M02A completion report — acquisition foundation — 2026-12-02

Implementer: Mistral. Reviewer: Codex (pending). Branch: `feat/m02a-acquisition-foundation`.

## 1. Branch, head, setup and verification commands, exact results

- Branch: `feat/m02a-acquisition-foundation` from `main` @ `ec7a7a2`.
- Commits: `02eb267` docs (planning review incorporation), `32be698` feat (M02A implementation), plus this report commit.
- Setup (repo root, dev Mac): `uv sync --locked`; `docker compose up -d db` (postgres:17, 127.0.0.1:5432); `uv run alembic upgrade head` (no new migration — `0001_initial` still the only revision; run scope already JSONB, so **no schema change was needed**); `cp config.example.toml config.toml` (git-ignored). macOS `.pth` workaround: commands run with `PYTHONPATH=$PWD`.
- Checks (2026-12-02 UTC), all from the repo root:

| Check | Command | Result |
| --- | --- | --- |
| Format | `uv run ruff format --check` | 44 files already formatted |
| Lint | `uv run ruff check` | All checks passed |
| Types | `uv run mypy` | Success: no issues in 20 source files (strict) |
| Tests | `ROLERADAR_TEST_DATABASE_URL=...roleradar_test uv run pytest` | **81 passed** in 0.73s (56 pre-M02 tests unmodified and passing + 25 new), mocked HTTP, disposable PostgreSQL 17 |
| CI | `.github/workflows/ci.yml` unchanged; runs on the PR | see PR |

New tests: `tests/test_config.py` (named scopes, legacy default merge, kind/adapter tables, cadence parsing, invalid tables, registry resolution incl. unknown kind), `tests/test_cli.py` (exit codes 2 for unknown source / disabled source / unknown scope, no DB or network needed), `tests/test_providers_ashby.py` (mapping, unlisted exclusion, single page, failure mapping, per-source pacing), `tests/test_ingestion_scopes.py` (named scope selects request params and is recorded in the run; unknown scope makes zero requests; source cadence refuses a second run across scopes with no run row created and allows it after the cadence; cadence 0 never refuses; Ashby end-to-end persist + deterministic replay; malformed board partial with valid rows persisted).

## 2. Bounded live runs (real providers, local DB only)

Terms/access rechecked 2026-12-02 UTC first: freehire `/terms` 200, `/docs/api` 200; jobicy feed page 200; Ashby docs 200. All runs below used the CLI exactly as documented in DEVELOPMENT.md. Counts from `GET /ingestion-runs` (runs 5-10; runs 1-4 are M01's).

| Run | Source / scope | Pages | Requests | Rows seen | Rejected | Inserted | Updated | Retries | Stop | Elapsed | Exit |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 5 | freehire `denmark` (`countries=DK&q=software&source_type=ats,company`) | 2 | 2 | 20 | 0 | 20 | 0 | 0 | max_pages | 659 ms | 0 |
| 6 | freehire `remote-dk` (`work_mode=remote&countries=DK&q=software`) | 2 | 2 | 20 | 0 | 11 | 9 | 0 | max_pages | 635 ms | 0 |
| 7 | freehire `default` (Copenhagen onsite/hybrid, M01 smoke scope) | 2 | 2 | 20 | 0 | 9 | 11 | 0 | max_pages | 672 ms | 0 |
| 8 | jobicy `eu-anywhere-engineering` (`geo=europe,anywhere&industry=engineering`) | 2 | 2 | 10 | 0 | 6 | 4 | 0 | max_pages | 1247 ms | 0 |
| 9 | ashby-teton (whole board, 1 page) | 1 | 1 | 39 | 0 | 39 | 0 | 0 | exhausted | 285 ms | 0 |
| 10 | ashby-pandektes (whole board, 1 page) | 1 | 1 | 7 | 0 | 7 | 0 | 0 | exhausted | 164 ms | 0 |

Cadence enforcement demonstrated live: an immediate second Jobicy run (`--scope denmark-all`) exited **4** with zero requests ("last run started 2s ago; minimum run interval is 3660s across all scopes"); an immediate Ashby `teton` re-run exited **4** (cadence 3600 s). All pages HTTP 200; no 429/`Retry-After`; freehire `meta.ignored_params` empty on every page (the page-fails-on-ignored-scope-param rule did not trigger); Jobicy's enforced 1 s spacing included in run 8's elapsed; freehire's 0.5 s offset pacing in all freehire runs. Total: 10 requests this session (6 freehire, 2 jobicy, 2 ashby) — far below every documented limit.

## 3. Evidence categories (per the reviewed acceptance approach)

- **Implemented provider adapters (kinds):** `freehire`, `jobicy` (extended), `ashby` (new) behind an explicit registry (`build_provider` looks up `SourceConfig.provider_kind`; unknown kind → exit 2).
- **Enabled source instances:** 4 — `freehire`, `jobicy`, `ashby-teton`, `ashby-pandektes`.
- **Configured search scopes:** freehire `default`, `denmark`, `remote-dk`; jobicy `default`, `denmark-all`, `eu-anywhere-engineering`; ashby boards `default` (snapshot=complete_board). Run records store scope name + params.
- **Successful live runs:** 6/6 completed (table above), plus 2 cadence refusals (exit 4, zero requests).
- **Relevant vacancy yield** (local DB aggregates via SQL, text match on location/geography): freehire 50 occurrences — 28 Denmark/Copenhagen-text, 23 remote, 21 onsite/hybrid; ashby-teton 39 — 17 Denmark (addressCountry), 8 remote; ashby-pandektes 7 — 5 Denmark; jobicy 16 — all remote, raw `jobGeo` labels preserved (e.g. "Canada, UK, USA").
- **Observed overlap:** freehire `remote-dk` vs `denmark`: 9 of 20 rows shared (updated, not duplicated — identity held); `default` vs prior scopes: 11 of 20 shared. jobicy `eu-anywhere-engineering` vs M01 `denmark-engineering`: 4 of 10 shared by `id`. No source-pair produced duplicate vacancies.
- **Permission or access blockers:** none for the four enabled sources (all keyless, terms rechecked). Jobdanmark/Jobbank remain `disabled-pending-approval`; Careers Denmark MCP `lookup-only` — none enabled in M02A, per the register.
- **Unknown eligibility / unresolved location evidence:** `denmark_eligibility=unknown` on all 112 occurrences (4 sources); freehire city filters still return some out-of-area rows (discovery signal only, raw text preserved); jobicy `jobGeo` labels uninterpreted; ashby remote rows carry no country restriction list (workplaceType only) — all inspectable via `/jobs`.

API spot checks (`uv run roleradar serve`, loopback): `/jobs?source=...` totals 50/16/39/7; an ashby-pandektes job shows credit `Ashby — Pandektes` + board URL, `listing_url`/`apply_url` to jobs.ashbyhq.com, `published_at` second precision, `denmark_eligibility=unknown`, `last_verified_at=null`; a jobicy job shows `work_mode=remote`, raw geography text, `provider_expiry_elapsed=false`.

## 4. M02A acceptance criteria

| Criterion | Status | Evidence |
| --- | --- | --- |
| Fresh install works; no schema migration needed (documented) | Met | Section 1; `alembic current` = `0001_initial (head)`; second upgrade no-op |
| Pre-M02 tests pass unmodified (contract preserved) | Met | 56 baseline tests untouched and passing within the 81 |
| Registry / kind / scopes / cadence unit tests | Met | test_config.py, test_cli.py, test_ingestion_scopes.py |
| Ashby fixtures + end-to-end + replay + partial-on-malformed | Met | test_providers_ashby.py, test_ingestion_scopes.py |
| Bounded live runs with ≥1 real vacancy per enabled source instance | Met | Section 2 (all 4 instances) |
| Run records carry scope names | Met | run.scope.scope asserted in tests; live runs show scope in API |
| Jobicy one-pass-per-hour enforced across scopes | Met | live exit-4 demonstration (run after run 8) + unit test |
| Evidence-category reporting (no numerical source target) | Met | Section 3 |
| ruff / mypy strict / pytest / CI | Met locally; CI on PR | Section 1 |
| Safe changes: no live payloads in diff, fixtures synthetic, no secrets, disabled source zero requests | Met | fixtures under tests/fixtures/ashby are synthetic; config.toml git-ignored; disabled-source test |

## 5. Owned decisions, deviations, questions for review

- **No schema migration:** run scope was already JSONB, so scope names live inside it; `min_run_interval_seconds` is config, not persisted. If review prefers a column, that is a trivial follow-up.
- **Cadence refusal creates no run row** and exits 4 (new exit code, documented in DEVELOPMENT.md and the CLI docstring). Alternative considered: recording a refused attempt as a failed run — rejected because it would pollute completion-rate stats with non-attempts.
- **`isListed=false` Ashby rows are excluded without counting as rejected**, so a healthy board run stays `completed`; the exclusion is documented in the adapter and tested. Absence from a board snapshot is recorded only as run data (`snapshot=complete_board`); **no missing/closure transitions exist in M02A** — M03 owns them, and failed/partial/filtered/empty responses cannot produce closure (no such code path exists).
- **Freehire request pacing moved into a shared `MinIntervalGate`** used by all adapters; freehire now gets `min_request_interval_seconds=0.5` in the example config for its nginx 2 req/s offset limit. Request limits are per source (provider instance), never per scope; run cadence is per source across scopes.
- **Example config uses `[sources.*.scopes.default]`** instead of the legacy `[sources.*.scope]` table; the loader still treats a legacy `scope` table as `default` (backward compatible, tested).
- **Live-verified scope count is smaller than configured scope count by design:** Jobicy allows one automated pass per hour, so only `eu-anywhere-engineering` was run live; `denmark-all` is exercised by the hourly scheduled passes from M02D onward. Freehire ran all three scopes (6 requests).
- Teton's board grew between the research probe (4 jobs) and the live run (39 listed jobs) the same day — board content changes; the run record and `first_observed_at` preserve what was seen.
- Open question for review: whether the cadence guard should also apply to manual replays of the *same* scope (currently yes, when configured — Jobicy's fair use counts a pass as a pass; a `--force` flag could be added if manual replay needs an override).

## Addendum — PR #3 review fixes (2026-12-02, after Codex review of `7ff25b8`)

Both P2 findings were fixed; the suite grew from 81 to 87 tests (`87 passed`; ruff format/check and mypy strict still clean):

1. **Unknown provider kind is a CLI configuration error.** `build_provider`'s `ValueError` is now caught at the CLI boundary: exit code 2 with a clear message and zero requests, instead of a traceback. New `test_unknown_provider_kind_exits_2_without_traceback`.
2. **Provider pacing stays inside the run budget.** `MinIntervalGate` (shared by freehire/jobicy/ashby) accepts a remaining-budget hook installed by the runner (`set_remaining_budget` on each provider); the pacing wait is capped by the remaining run budget and, after the wait, the gate raises the new non-retryable `RunBudgetExceededError` instead of letting a request go out past the budget. The service maps it to `stop_reason=run_budget_exceeded` without retry. New `tests/test_pacing.py` (capped wait, raise-on-exhausted, uncapped without hook, normal within budget) and `test_provider_pacing_never_exceeds_run_budget` (60 s source interval vs 20 s run budget: one request sent, run stops `run_budget_exceeded`, elapsed ≤ budget).
