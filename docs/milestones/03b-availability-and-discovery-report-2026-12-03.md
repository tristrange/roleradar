# M03B completion report — availability and discovery — 2026-12-03

Implementer: Mistral. Reviewer: Codex (pending). Branch: `feat/m03b-availability-and-discovery` from merged main `1ddb418`. Not merged; M03C not started. Commits: `b9679c3` schema (migration `0005_availability_ledger`) + config, `fabb4e9` availability projection + lifecycle writers + providers + request groups + ingestion + read API + M03A follow-up fixes, `4e6ae45` dashboard, `74b9619` acceptance-matrix tests, `a870bbe` eval-report accounting, `docs(m03b)` docs + this report.

## 1. Verification commands and exact results (2026-12-03 UTC, dev Mac)

Setup: `uv sync --locked`; `docker compose up -d db` (postgres:17, 127.0.0.1:5432); `config.toml` copied from `config.example.toml` (now carries `[availability]`, `[[request_groups]]`, Jobicy `[sources.jobicy.availability]` + `avoid_minute = 0`).

| Check | Command | Result |
| --- | --- | --- |
| Format | `uv run ruff format --check` | 93 files already formatted |
| Lint | `uv run ruff check` | All checks passed |
| Types (backend) | `uv run mypy` | Success: no issues in 37 source files (strict) |
| Tests (backend) | `ROLERADAR_TEST_DATABASE_URL=…roleradar_test uv run pytest` | **309 passed** (274 pre-M03B preserved/adapted + 35 new), disposable PostgreSQL 17 |
| Types (frontend) | `cd frontend && npm run typecheck` | clean |
| Tests (frontend) | `cd frontend && npm test` | **19 passed** (incl. new inspection-toggle test) |
| Install+build | `cd frontend && npm ci && npm run build` | installed; built (dist) |
| Clean migration ×2 | `alembic upgrade head` on fresh `roleradar_m03b_clean2`, twice | 0001→0005 applied (5 steps), second run no-op, `alembic current` = `0005_availability_ledger (head)` |
| Populated migration | `tests/test_m03b_groups.py::test_populated_0004_upgrade_charges_preupgrade_requests_to_groups` (dedicated DB) | 0004→0005: pre-upgrade ledger rows on `jobicy.com`/`api.ashbyhq.com` charged to their groups (`jobicy`, `ashby-posting-api`), non-group hosts NULL; `source_policies` backfilled (12 rows, himalayas `remove_expired=true`); occurrence availability columns exist and start NULL (verification unknown); run status counters present |

New backend tests: `tests/test_m03b_snapshots.py` (9), `tests/test_m03b_status.py` (9), `tests/test_m03b_api.py` (7), `tests/test_m03b_groups.py` (7 incl. populated migration), `tests/test_m03a_followups.py` (3). Four existing `test_api.py` assertions were adapted to the specified M03B feed semantics (provider-expired rows leave the default feed, stay inspectable via `availability=inspect`); all other pre-existing tests pass unchanged.

## 2. Migrations and live catalog

- **Clean database**: `roleradar_m03b_clean` and `roleradar_m03b_clean2`, `alembic upgrade head` twice each, head = `0005_availability_ledger` (§1).
- **Disposable preview copy** `roleradar_m03b_preview` (`CREATE DATABASE … TEMPLATE roleradar`, scheduler verified stopped): `0004→0005`, second run no-op; group backfill visible (jobicy 5 rows → `jobicy`, ashby 3+3 → `ashby-posting-api`); 12 `source_policies`; 0 rows with status (verification starts unknown); API smoke on 1631 vacancies: feed total 1631 all `active`, inspect 1631, summary `by_availability={active:1631}`.
- **Live catalog** (`roleradar`, 1631 vacancies / 1632 occurrences / 40 runs before): scheduler process verified absent before any write (`ps`, §5); live `alembic upgrade head` applied `0004→0005`, second run no-op; counts unchanged (1631/1632); group backfill + policies applied as in preview.

## 3. Bounded live status smoke (2026-12-03 UTC, within each provider's cadence and request limits)

Both sources were cadence-eligible (ashby last run 16:42 + 3600 s; jobicy last run 17:17:32 + 3660 s):

- `roleradar ingest --source ashby-teton --max-pages 1` → `completed`, 39 rows seen/updated, 0 retries. `board_coverage`: `trusted_raw_count=39`, `last_snapshot_outcome=validated`, 0 unlisted, 0 quarantined, 0 missing.
- `roleradar ingest --source ashby-pandektes --max-pages 1` → `completed`, 7 rows, elapsed 59.6 s — the second board GET waited out the shared `ashby-posting-api` group minimum interval (60 s) live; both requests recorded under the group key.
- `roleradar ingest --source jobicy --max-pages 2 --page-size 10` → `completed`, 2 feed pages (20 rows), then the in-pass status phase: `status_batches=1 status_ids_checked=53 status_failures=0` — **51 `active`, 2 `closed`** (listing-level closure; both occurrences now leave the active feed and remain inspectable with attribution and the Jobicy `url`). Feed + status requests (3 total) all recorded under the shared `jobicy` group. Live read check: feed total 1629 vs inspect 1631; `by_availability={active:1629, provider_closed:2}`; `GET /sources/jobicy` `recheck_due` back to 0. `eval-report` prints the new status counters, longest gap and per-group request lines.

Fixture-based provider verification remains the reproducible gate (35 new tests); the live smoke above is the separate bounded result, within cadence/limits.

## 4. Acceptance matrix mapping (M03B)

| Requirement | Status | Evidence |
| --- | --- | --- |
| Typed occurrence-level availability evidence (status, receipt/response/effective times, attempt health, omission/unlisting with run) | Met | migration 0005 + `source_occurrences` columns; `catalog/lifecycle.py`; `test_m03b_status.py` |
| Canonical availability projection; listing-level vs canonical closure distinguished | Met | `catalog/availability.py`; synthetic closure facts (`vacancy_closure_facts`) with conflict → recheck; `test_m03b_api.py::test_canonical_closure_synthetic_evidence` |
| Complete + suspicious authoritative snapshots (empty-when-populated, >50% shrink, schema drift, wrong tenant, unlisted-in-raw) | Met | `decide_snapshot`/`commit_snapshot` atomic with the page write; `test_m03b_snapshots.py` (9 tests, zero false closure transitions) |
| Failed/partial/malformed/filtered/rolling responses never produce closure | Met | 500/invalid-envelope/rolling-scope/page-write-rollback tests; no `missing_since` transitions |
| Jobicy exact-ID-set validation, enums, duplicates, freshness budget at receipt, cache age, invalid timestamps | Met | `fetch_status_batch`; `test_m03b_status.py` provider tests |
| Stale and conflicting evidence; older facts ignored; equal-current conflict → recheck; newer active supersedes; feed sighting cannot reopen closed; reopening only via fresh explicit verification | Met | `apply_status_batch`; freshness projection tests |
| Provider closure with a surviving independent active occurrence | Met | `test_m03b_api.py::test_provider_closure_does_not_suppress_independent_occurrence` + live (2 closed Jobicy listings, feed 1631→1629) |
| Board omission/unlisting suppresses mirror-only discovery; employer evidence keeps it discoverable | Met | `vacancy_availability` + `qualifying_pairs`; `test_m03b_api.py::test_board_omission_suppresses_mirror_only_discovery` |
| Availability-aware API filtering, pagination, summary counts; apply link / qualifying source / search evidence from nonqualifying occurrences withheld | Met | `api/app.py` (projection before filter/count/pagination/source; one clock + REPEATABLE READ snapshot per request); `test_m03b_api.py` |
| Inspection mode explicit and independent of geographic views; reason/scope/evidence time on the wire | Met | `availability=discoverable|inspect`; `AvailabilityOut` on Job/OccurrenceOut/JobList/summary; dashboard toggle; `test_m03b_api.py` + frontend test |
| Shared provider/host request-limit groups + cadence accounting; backfill charging pre-upgrade in-window requests; shrunken-cap wait; attempts incl. retries recorded | Met | `[[request_groups]]`, ledger group scope, gate hooks; migration backfill test; `test_m03b_groups.py`; live group pacing observed |
| Configurable freshness limits (7d observation, 24h Jobicy verification, 1h status budget) | Met | `[availability]` + per-source `[sources.<key>.availability]`; freshness tests |
| Status inside the eligible Jobicy pass, bounded batches, oldest-attempt-first, failure preserves feed pages, separate counters, avoid minute 00, no parallel poller, pass limit across instances (duplicate enabled Jobicy rejected; named scopes) | Met | `_run_status_phase`, `avoid_minute`, `_check_pass_limited_kinds`; `test_m03b_status.py` service tests + live run 43 |
| Restricted-content erasure and read-time visibility (incl. source removed from config) | Met | `source_policies` store + `restricted_sources` union; `test_m03b_api.py::test_restricted_erasure_read_time_and_retention_survive_config_removal` |
| Existing regression suite preserved | Met | 274 pre-M03B tests pass (4 assertions adapted to the specified new feed semantics, documented above); 309 total |
| Backend/frontend checks, clean+populated migrations, dated report, focused commits, PR for review, no merge | Met | §1–§2, this report; branch pushed, PR opened, not merged |

## 5. Operational safety (scheduler process state)

- **Before any migration or incompatible catalog change**: verified NO `roleradar`/`schedule` process was running (`ps -ef`, twice: 18:17 and 19:09 UTC). The M03A persistent scheduler (pid 88756) had run ticks 1–2 (17:19/17:24 UTC, all cadence-skips, zero requests) and was gone by 18:17 UTC — the process did not survive the harness session restart between those times; no app-level cause is assigned to that gap. All previous evaluation evidence is preserved (`/tmp/roleradar-schedule.log` appended, `ingestion_runs` 30–49, `provider_requests` ledger intact).
- **Writes coordinated with the writer lock**: preview copy upgraded first, then live `0004→0005` with the scheduler stopped; second run no-op.
- **After verification**: the seven-day evaluation was restarted as ONE persistent process via the Runtime process manager (`tools.process.start`, processId `process-5e9667186f2e-…`, OS pid 18724, `uv run roleradar schedule --tick-seconds 300 --max-pages 2 >> /tmp/roleradar-schedule.log 2>&1`, `PYTHONUNBUFFERED=1 PYTHONPATH=$PWD`). Verified exactly one schedule process chain; tick 1 at 19:11 UTC finished exit 0 (all 9 enabled sources; jobicy correctly cadence-skipped — the manual smoke ran it at 19:09; no duplicate). A shell-`nohup` attempt does not survive the tool call (same finding as M03A) and left nothing behind. The trial remains **non-blocking**; report due ~2026-12-10.

## 6. M03A follow-up findings (fixed + regression tests)

1. `_allocate_handle()` could restore a `review_needed` alias → restoration query now requires `state = 'resolvable'`; `test_m03a_followups.py::test_allocate_handle_does_not_restore_review_needed_alias`.
2. Split with a disappeared anchor keeps the original handle as a content-free unresolved reference when the surviving groups cannot be disambiguated → `test_split_with_disappeared_anchor_keeps_original_handle_unresolved` (purge anchor, reject the remaining pair; original handle `content_free`, survivors in two fresh handles, handle not reused).
3. Stored match evidence now refreshes when endpoints and rule are unchanged but the underlying evidence changed (comparison includes the typed evidence payload) → `test_match_evidence_refreshes_when_underlying_evidence_changes`.
4. Retention obligations remain enforceable when a source is removed from configuration (not merely disabled): durable `source_policies` store, upserted on every writer pass, read by retention enforcement AND the read-time visibility constraint (conservative union with config) → `test_m03b_api.py::test_restricted_erasure_read_time_and_retention_survive_config_removal`.

## 7. Deviations, assumptions, outstanding issues

- **Assumption:** a vacancy without any link still appears in discovery when it has a fresh qualifying occurrence — the "eligible source link" rule governs which link is advertised, not vacancy presence (keeps the M02B filter semantics intact).
- **Assumption:** canonical closure (`vacancy_closure_facts`) has no M03 production signal, per the brief; covered by synthetic verified evidence only. Before M04, source namespace / ATS vendor / tenant / region mappings must be explicitly validated rather than relying on source-key naming conventions (carried to M04 planning; the Ashby tenant check now validates posting URLs against the configured board).
- **Read-side approach:** list responses compute the availability projection in Python inside one REPEATABLE READ transaction (one clock). At the current catalog size (~1.6k vacancies) this is fast (measured well under 100 ms on the live catalog); if the catalog grows by orders of magnitude, revisit with SQL-side predicates.
- **Outstanding for M03C / review:** the `/jobs` `q` occurrence-level search question carried from M02C remains open; the real-example labelled identity review (private, source terms permitting) remains a Codex review item with separately reported aggregate counts; the seven-day evaluation report is due ~2026-12-10 (running, non-blocking); scheduler interruption 17:24–18:17 UTC documented in §5 with no assigned cause.
- No new ATS adapters, ranking, scraping, LinkedIn integration or frontend redesign were added.

## Handoff

Branch `feat/m03b-availability-and-discovery` (6 focused commits on `1ddb418`) pushed; PR opened for Codex review; **not merged**; M03C not started. All checks green locally (§1: ruff format 93 files, ruff/mypy clean, 309 backend tests, frontend npm ci + typecheck + 19 tests + build); live catalog upgraded to `0005` with the scheduler verified stopped, live bounded smoke recorded (§3), and the seven-day evaluation restarted as a single persistent process (§5). Awaiting Codex review.

## Addendum — final test counts after PR #8 review fixes (recorded in M03C, 2026-12-03)

The "309 passed" in §1 predates the final PR #8 review fixes. The exact count on merged main `ea185bb` is **312 backend tests** (collected on `ea185bb`: 312; full suite green with exit 0). On this dev machine one of them intermittently errored at setup (`test_m03b_groups.py::test_group_window_shared_across_sources_and_endpoints`, lock timeout on the fixture TRUNCATE) because `test_m03b_api.py` leaked an unclosed session holding a lock on `source_policies`; the leak was fixed in M03C (`dc977a0`), after which the full suite is green: 312 passed on main, **329 passed** on the M03C branch (312 + 17 new M03C tests). Frontend unchanged at 19 tests.
