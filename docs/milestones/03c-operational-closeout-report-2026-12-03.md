# M03C completion report — operational closeout — 2026-12-03

Implementer: Mistral. Reviewer: Codex (pending). Branch: `feat/m03c-operational-closeout` from merged main `ea185bb`. Not merged; M04 not started. Commits: `dc977a0` test-flake fix, `0b7ea1a` failure isolation, `abe6318` availability corrections, `15b08d0` report corrections, `ca2d017` launchd scheduler, plus this docs/report commit.

## 1. Verification commands and exact results (2026-12-03 UTC, dev Mac)

Setup: `uv sync --locked`; `docker compose up -d db` (postgres:17, 127.0.0.1:5432); `config.toml` present (git-ignored); scheduler verified stopped before any live read (`ops/scheduler.sh ensure-stopped` → OK; `pgrep -f "roleradar schedule"` empty).

| Check | Command | Result |
| --- | --- | --- |
| Format | `uv run ruff format --check` | 98 files already formatted |
| Lint | `uv run ruff check` | All checks passed |
| Types (backend) | `uv run mypy` | Success: no issues in 37 source files (strict) |
| Tests (backend) | `ROLERADAR_TEST_DATABASE_URL=…roleradar_test uv run pytest` | **329 passed** (exit 0; merged-main `ea185bb` baseline is 312, so +17 new M03C tests), disposable PostgreSQL 17 |
| Types (frontend) | `cd frontend && npm run typecheck` | clean |
| Tests (frontend) | `cd frontend && npm test` | **19 passed** |
| Install+build | `cd frontend && npm ci && npm run build` | installed; built (dist) |
| Clean migration ×2 | fresh DB `roleradar_m03c_clean`, `alembic upgrade head` twice | 0001→0005 applied (5 steps), second run no-op, `alembic current` = `0005_availability_ledger (head)` |

No schema change in M03C (all corrections are logic/config), so no new Alembic revision; populated-migration coverage is unchanged and green inside the suite (`test_migration_m03a.py`, `test_m03b_groups.py::test_populated_0004_upgrade_charges_preupgrade_requests_to_groups`). New backend tests: `tests/test_m03c_failures.py` (8), `tests/test_m03c_availability.py` (5), `tests/test_m03c_report.py` (4). Two pre-existing tests that encoded the old blanket page-write catch were updated to the new infrastructure contract (`test_ingestion.py::test_page_write_failure_is_infrastructure_and_finalizes_run`, `test_m03b_snapshots.py::test_page_write_rollback_leaves_no_coverage_transition`); fixtures representing normal linked listings were given per-occurrence default links (`test_api_filters.py`, `test_geo.py`, `test_matching.py`, `test_api.py`, `test_m03b_api.py`); the M03B canonical-closure test now asserts the no-age-out rule.

## 2. Operational failure isolation (M03C §1)

- `InfrastructureError` (categories `db`/`catalog`) in `roleradar/ingestion/lock.py`, raised for unreachable/failing database at lock acquisition too (never misreported as lock-busy).
- Adapter errors contained at the provider boundary in both fetch paths (`_fetch_with_retries`, `_fetch_status_with_retries`): unexpected non-`FetchError` exceptions become the sanitized stop reason `adapter_error:<ExceptionType>` (type name only; stop_reason column capped at 50 chars); `SQLAlchemyError` inside a provider call (ledger/pacing) is re-raised as infrastructure.
- Page/status writes: ANY failure in the catalog write path (no provider code there) rolls back and raises infrastructure; the run is finalized with `stop_reason=infrastructure_error`, `failure_summary=infrastructure_error:<category>`, outcome FAILED, and accurate committed counters — never `page_write_failed`, never source success. `run_all_pass` records the error pass and stops (remaining sources not started); CLI `ingest`/`ingest --all` exit 5; `run_schedule` logs the tick as stopped (code 5) and never continues blindly in-pass.
- Provider cleanup: `close()` runs in `finally`; cleanup failures are source-local (`cleanup_error:<Type>`, appended to the failure summary, run becomes partial — not "completed"); database failures during cleanup are infrastructure; `KeyboardInterrupt`/`SystemExit` propagate (lock reconciles the stale run to failed/interrupted on next acquisition).
- `_run_status_phase` / `_record_status_failure`: broad `BaseException` handlers removed. Status-batch write failures roll back and raise infrastructure (feed pages stay committed); attempt-health write failures raise infrastructure instead of being swallowed; ordinary provider status failures still only touch attempt health with separate counters.
- Lock, shutdown, pacing, cadence and retry guarantees preserved (lock-busy exit 3, stop_event between sources, cadence exit 4, retry budget unchanged — covered by the pre-existing suite plus the new fault-injection tests).
- Two-source fault-injection tests (`test_m03c_failures.py`, 8 tests): fetch failure isolated + next source continues; partial run with accurate committed counters; cleanup failure sanitized + pass continues; DB page-write failure → infrastructure, run finalized distinctly, pass stops (second source never started); KeyboardInterrupt propagates + lock reconciles; status-phase write failure → infrastructure; attempt-health write failure not swallowed; ordinary status failure regression (feed pages preserved, separate counters).

## 3. Focused availability corrections (M03C §2)

- **Closed-listing recheck policy:** `select_recheck_due_ids`/`count_recheck_due` now share `recheck_due_conditions()` and select previously CLOSED listings whose discovery sighting is newer than their closure evidence as bounded reopening candidates (numeric IDs only, ≤100/batch, oldest-attempt-first, inside the source's own eligible pass — provider-compliant for Jobicy's documented batch route). A feed sighting alone never reopens; only a fresh explicit `active` does (tested). Recorded in SOURCES.md (Jobicy row).
- **Aged active verification fallback:** `occurrence_availability` falls back to observed only when the sighting is ≥ the verification evidence (evidence ordering) AND fresh; the recheck selection is the exact complement (both directions tested).
- **Canonical closure persistence:** confirmed closure no longer ages out (`closure_max_age_seconds` retired from config; the key is ignored in older config files). Conflict requires fresh active evidence NEWER than the closure fact (→ recheck); older fresh verification is superseded by the newer closure authority. ADR 0005/M03 reopening/conflict rules followed; regression tests in `test_m03c_availability.py` + updated `test_m03b_api.py::test_canonical_closure_synthetic_evidence`.
- **Linkless vacancies (decision):** normal discovery now requires an eligible source link (absolute HTTP(S) listing/apply URL) on a qualifying occurrence — the feed stays actionable (ADR 0005); linkless vacancies stay inspectable via `availability=inspect`/detail, labelled `no_link` (frontend label added). Decision documented in `availability.py`, ARCHITECTURE.md, DEVELOPMENT.md. Live-catalog check (read-only): all 1828 active vacancies have ≥1 linked occurrence → no live-feed change. No new production closure signals or provider adapters were introduced.

## 4. Operational reporting (M03C §3)

- `eval-report` no longer prints expected/missed-run estimates (`exp`/`miss` removed; the header states why they are not measurable). Completion rate carries its explicit denominator (`98% (48/49)`); disabled sources and zero-attempt sources report `n/a (disabled)` / `n/a (0 runs)` — not a penalizing 0%. Unfinished/interrupted runs get their own `unfin` column and TOTAL count. Longest observed run gap is a measurement with no attributed cause; nothing is labelled sleep/downtime. The per-source detail line now also reports the current configuration (enabled, cadence, min interval, request window, status route, avoid_minute) next to the separate listing-verification counters; request-group request lines unchanged. 4 new tests in `test_m03c_report.py`.
- Live run (2026-12-03 20:38 UTC, scheduler verified stopped): window header 2026-11-26..2026-12-03; **actual recorded activity 2026-12-02 16:51 → 2026-12-03 19:12 UTC (~26.4 h, NOT seven uninterrupted days)**: TOTAL runs=49 completed=48 partial=0 failed=1 unfinished=1 completion_rate=98% (48/49) retries=0 requests=47 retention_removals=0; jobicy status_batches=1 status_ids=53 status_failures=0 (separate); longest_gap=7.6h (hourly sources), 9.2h (remotive). Documented interruptions: run 36 (freehire, 16:42:25 UTC) reconciled to failed/`interrupted`; the scheduler process was absent between 17:24 and 18:17 UTC (no cause assigned) and between 19:12 UTC and now; existing evidence (`ingestion_runs`, `provider_requests`, `/tmp/roleradar-schedule.log`) is preserved.

## 5. Reliable local scheduler operation (M03C §4)

- `ops/com.roleradar.scheduler.plist` (template) + `ops/scheduler.sh` (install/start/stop/status/logs/ensure-stopped/remove). RunAtLoad=false — installation registers but never auto-starts (no automatically starting system service without owner approval; nothing was installed during this batch). KeepAlive + detached launchd session addresses the repeated session-restart failure; the script refuses to start a duplicate instance and the DB advisory lock is the second guard. Persistent unbuffered logs at `~/Library/Logs/roleradar/scheduler.log` (PYTHONUNBUFFERED=1, PYTHONPATH workaround). Loopback-only privacy boundary unchanged (local CLI only; API loopback).
- Verified without installing: `bash -n`, rendered plist passes `plutil -lint` and parses with correct label/args/RunAtLoad=false/KeepAlive=true/log paths; `ops/scheduler.sh ensure-stopped` → OK (exit 0) and `status` works.
- DEVELOPMENT.md documents the launchd recipe and the `ensure-stopped` guard required before migrations or live catalog writes (migrations don't take the advisory lock). The evaluation remains non-blocking; report the ACTUAL window and documented interruptions (§4 above), never implied seven uninterrupted days.

## 6. M03 release evaluation (M03C §5)

- **Synthetic labelled set** (`tests/test_m03a_labelled_set.py`, reused unchanged — no unresolved correctness cases required expansion): **33 labelled pairs, TP=14, FP=0, FN=0, TN=17, precision=1.0, recall=1.0, unresolved=[] (2 indeterminate pairs excluded from both denominators)**, rule version `m03a.1`. Zero false automatic merges; every predicted merge in the set is a labelled same pair (no unreviewed predicted merge); supported true positives demonstrated. Sample: synthetic adversarial fixtures in Git (mirrors, near-miss requisitions, conflicting ID/URL, reposts, absent evidence, transitive groups, provider-host/generic URLs, Himalayas exclusion). A synthetic-only result establishes behavior on that set; it cannot estimate market-wide precision.
- **Real-example private review** (source terms permit; aggregate counts only, no provider content committed): the live catalog has exactly **1 predicted merge** (`match_edges` id=2, rule `upstream_board_id`, version `m03a.1`); both endpoints were privately verified against the official sources (Ashby public board presence + Freehire upstream claim) → **TP=1, FP=0**; no unreviewed predicted merge. **8 sampled non-merged same-title cross-source pairs** were reviewed and all labelled different (distinct posting-level evidence) → **TN=8**. FN is not measurable on real data without exhaustive labelling (stated limitation). Synthetic and real results reported separately above.
- **Lifecycle tests:** `test_m03b_snapshots.py` (10), `test_m03b_status.py` (10), `test_m03c_availability.py` (5) all pass — the fixture matrix (complete/partial/failed/filtered/rolling/truncated/empty/suspicious snapshots, stale/conflicting checks, explicit closed with independent active source, reopening, expiry, finalization failure, contention) shows **zero false closure transitions**.

## 7. M04 preparation (M03C §6 — documentation only)

`docs/milestones/04-danish-employer-expansion.md` (draft, not started) records: explicitly verified source-namespace/ATS-vendor/tenant/region mappings; Copenhagen-first employer registry expansion; reusable Ashby/Greenhouse/Lever and further ATS adapters where justified (verified per adapter before enabling absence checks); shared provider pacing (`[[request_groups]]`) and the single launchd-managed scheduler as boards grow; incremental relevant Danish vacancy yield rather than total catalog size; basic deterministic personalized ranking shortly after sufficient employer coverage. ROADMAP.md M04 row points to the draft. Nothing implemented.

## 8. Documentation updates

ARCHITECTURE.md (failure isolation, scheduler operation, report corrections, availability corrections), DEVELOPMENT.md (launchd recipe + ensure-stopped guard, eval-report description, exit code 5, linkless feed note), ROADMAP.md (M03 status incl. M03C, M04 pointer), SOURCES.md (Jobicy recheck-policy evidence), config.example.toml (`closure_max_age_seconds` retired, key ignored in older files), M03B report addendum with the exact final test counts (main `ea185bb` = 312 backend tests, not 309; M03C branch = 329).

## 9. Deviations, assumptions, outstanding issues

- Linkless-feed decision reverses the M03B report's stated assumption ("linkless vacancies appear in discovery"); documented as the M03C review decision with zero live-catalog impact (1828/1828 linked).
- Infrastructure classification treats any non-`FetchError` failure in the catalog write path as infrastructure (`catalog`), since that path contains no provider code — conservative: the pass stops rather than claiming partial success.
- The launchd job was NOT installed on the dev Mac (owner approval required for any start); only rendering/validation and the ensure-stopped/status paths were exercised.
- The seven-day evaluation is still open and non-blocking: actual recorded window ≈ 2026-12-02 16:51 → 2026-12-03 19:12 UTC with the documented interruptions (§4); the scheduler is currently stopped and can be restarted with `ops/scheduler.sh install && ops/scheduler.sh start` after review.
- Still open from earlier batches (backlog, not blocking M03 correctness): the `/jobs` `q` occurrence-level search question (M02C).

## Handoff

Branch `feat/m03c-operational-closeout` (6 focused commits on `ea185bb`) pushed; PR opened for Codex review; **not merged**; M04 not started; no new ATS adapters, no ranking, no frontend redesign. All checks green (§1: ruff format 98 files, ruff/mypy clean, **329 backend tests**, frontend npm ci + typecheck + 19 tests + build; clean migration ×2 to `0005_availability_ledger`). Live catalog untouched by this batch except read-only checks; all prior evaluation evidence preserved. Awaiting Codex review.
