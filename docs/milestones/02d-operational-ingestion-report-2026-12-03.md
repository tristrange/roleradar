# M02D completion report — operational ingestion — 2026-12-03

Implementer: Mistral. Reviewer: Codex (pending). Branch: `feat/m02d-operational-ingestion` from `main` @ `eb44d39`; not merged; M03 not started. Commits: `e4615b1` config+schema (migration `0003_operational_state`), `a6f2bdb` ledger/rotation/`ingest --all`/scheduler/retention, `98ea403` `/sources` health + publication precision, `8978195` identity + geo corrections (ADR `0003`), `b219986` dashboard sources panel, `cf665f3` config.example operational defaults, `4af284b` docs.

## 1. Branch, head, setup and verification commands, exact results

- Setup (repo root, dev Mac): `uv sync --locked`; `docker compose up -d db` (postgres:17, 127.0.0.1:5432); `cp config.example.toml config.toml`; `uv run alembic upgrade head`; commands run with `PYTHONPATH=$PWD` (macOS `.pth` workaround). Frontend: `npm ci` already installed.
- Checks (2026-12-03 UTC), repo root unless noted:

| Check | Command | Result |
| --- | --- | --- |
| Format | `uv run ruff format --check` | 72 files already formatted |
| Lint | `uv run ruff check` | All checks passed |
| Types (backend) | `uv run mypy` | Success: no issues in 34 source files (strict) |
| Tests (backend) | `ROLERADAR_TEST_DATABASE_URL=…roleradar_test uv run pytest` | **234 passed** (187 pre-M02D unmodified and passing + 47 new), disposable PostgreSQL 17 |
| Types (frontend) | `cd frontend && npm run typecheck` | clean |
| Tests (frontend) | `cd frontend && npm test` | **18 passed** (16 pre-M02D + 2 new) |
| Build (frontend) | `cd frontend && npm run build` | ✓ built (dist served by `roleradar serve`) |

New backend tests: `tests/test_operational.py` (17: cross-invocation ledger pacing, window cap across invocations, ledger prune, deterministic scope rotation + observability, `run_all_pass` disabled/cadence skips + lock busy + exit codes, no-backlog eligibility after sleep, schedule ticks + immediate stop, Jobicy-style one-pass-per-hour across scopes, retention single/multi-source removal incl. match-evidence snapshot and run counter, evaluation report), `tests/test_api.py` (+4: `/sources` projection incl. never-run sources, detail + 404, next-eligible with cadence, `published_at_precision`), `tests/test_matching.py` (+6 ADR 0003 adversarial: generic careers URL, shared apply landing, distinct requisitions, provider-host URL, empty patterns disable, config compile/validate), `tests/test_geo.py` (+~20 parametrized adversarial regressions), `tests/test_config.py` (+2 operational field parsing/validation).

- Migrations: **existing catalog** (`roleradar` DB, 964 vacancies / 965 occurrences / 15 runs / 2 match rows before): `uv run alembic upgrade head` applied `0002 → 0003`; second run a no-op; `alembic current` = `0003_operational_state (head)`; counts preserved (964/965/15/2), `provider_requests` + `occurrence_removals` present. **Clean database** (`roleradar_clean`): `upgrade head` ran `→ 0001 → 0002 → 0003`, run twice, `alembic current` = head.

## 2. Bounded live verification (2026-12-03 UTC, dev Mac, within every source limit)

All runs below used the CLI against the local DB; the persistent ledger recorded every request (1 per source this session; see `provider_requests`).

- `uv run roleradar schedule --tick-seconds 5 --max-ticks 2 --max-pages 1` → exit 0, clean stop after 2 ticks. Tick 1 ran runs 16–23: arbeitnow (300 seen/updated), ashby-pandektes (7), ashby-teton (39), freehire `denmark` (rotated scope; 10 seen, 1 inserted, 9 updated), himalayas (20 updated), jobicy `denmark-all` (rotated; 10 seen, 9 inserted, 1 updated), remoteok (100 seen, 3 inserted), weworkremotely (100 updated) — all `completed`, 0 retries; **remotive skipped** (last run 5717 s ago < 21600 s cadence, zero requests). Tick 2: all 9 enabled sources cadence-skipped, zero requests. Disabled/lookup-only sources (jobdanmark, jobbank, careersdenmark) never entered the pass — zero requests.
- `uv run roleradar ingest --all --max-pages 1` immediately after → `0 ran, 9 skipped, exit 0` (all cadence-skipped, zero requests, no run records).
- `uv run roleradar ingest --source jobicy --max-pages 1` → **exit 4** ("last run started 30s ago; minimum run interval is 3660s across all scopes; no requests were made"). `ingest --source careersdenmark` → **exit 2** (disabled, zero requests).
- Scope rotation observed live: freehire serviced `denmark` and jobicy `denmark-all` on the schedule pass (least-recently-run of each source's 3 scopes), recorded on the run records (`scope.scope` + `requested_scope: "next"`).
- `uv run roleradar retention --all --dry-run` then `--all` → exit 0, **0 removals** — correct: no stored occurrence is expired yet (earliest himalayas `expires_at` is 2026-12-10; 162 stored expiry stamps, 0 elapsed). The removal path itself is proven by tests (single-source expiry deletes occurrence+vacancy with an audit row; multi-source removal preserves the vacancy and other occurrences, recomputes fields/eligibility, snapshots match evidence) and will trigger during the seven-day evaluation.
- `GET /sources` → 200, 12 items: per-source enabled state, scopes, cadence, last attempted run vs last success, last serviced scope, occurrence/vacancy counts, freshness, `next_eligible_at`, `eligible_now`, retention counters; never-run disabled sources appear with nulls. `GET /sources/jobicy` → 200; `GET /sources/ghost` → 404. `roleradar serve` smoke: `/health` 200, `/sources` JSON 200, SPA `/` 200 (rebuilt dist).
- `uv run roleradar eval-report --days 2` → per-source table (runs/outcomes/rate/retries/freshness/reqs/removals/expected-vs-missed/scope coverage), e.g. freehire `3/3 scopes run`, jobicy `3/3`, 100% completion, disabled sources 0 runs/0 requests.
- **Seven-day evaluation started (non-blocking)** after verification: `roleradar schedule --tick-seconds 300 --max-pages 2` running in the background (session process `process-2742ae0b1042-…`, log `/tmp/roleradar-schedule.log`; first ticks correctly cadence-skip everything that just ran). Recipe + start/stop/metrics commands documented in [DEVELOPMENT.md](../DEVELOPMENT.md#seven-day-operational-evaluation-m02d-non-blocking); report via `roleradar eval-report --days 7` delivered with the M03 review. It does not gate M03 or unrelated work; stop with SIGTERM.

## 3. M02D acceptance criteria

| Criterion | Status | Evidence |
| --- | --- | --- |
| `ingest --all`: every enabled source once, one lock, one run record per source, cadence respected; disabled/lookup-only zero requests | Met | §2 live (runs 16–23; skips; exit 0) + tests `test_run_all_pass_*` |
| Local scheduling with clean shutdown, no queue/workers/paid services | Met | `schedule --max-ticks 2` live (exit 0) + tests; launchd/cron alternative documented |
| Configurable source-specific cadence | Met | `min_run_interval_seconds` per source in config (freehire 3600, jobicy 3660, remotive 21600, …) |
| Provider-compliant selection/rotation of named scopes, deterministic + observable | Met | `--scope next` rotation (never-run first, then LRU, ties by name), recorded on run records; live: freehire→denmark, jobicy→denmark-all; tests |
| Source health endpoints + dashboard info | Met | `GET /sources`, `GET /sources/{key}` + SourcesPanel; live §2 + API tests |
| Graceful failure handling, clean shutdown, preserved locking/retries/atomic commits/failure semantics | Met | lock/cadence/exit-code paths unchanged and re-tested; scheduler catches per-source failures and stops on signal |
| Retention enforcement per register; Himalayas expired listings removed incl. already-stored | Met (code + tests); live currently 0 expired | `retention.remove_expired` enforced per run/schedule/CLI; audit log; multi-source semantics tested |
| Request limits at source level ACROSS invocations | Met | `provider_requests` ledger wired into the pacing gate; interval + rolling window cap; tests + live ledger rows |
| Jobicy never multiple automated passes/hour across scopes | Met | cadence 3660 s across all scopes + rotation; live exit 4 + schedule skips; test `test_jobicy_style_cadence_…` |
| Missed runs while asleep: no uncontrolled backlog | Met | eligibility from latest run start only; test `test_source_eligibility_ignores_missed_ticks_no_backlog` |
| Multi-source removal: preserve other occurrences, recompute canonical fields/eligibility, don't delete vacancy, handle matches/evidence | Met | `test_retention_multi_source_removal_preserves_vacancy_and_recomputes` |
| Single + multi-source expiry/removal tests | Met | `tests/test_operational.py` retention tests |
| No unattended acquisition for sources whose retention can't be satisfied | Met | all 9 enabled sources satisfiable (Himalayas via remove_expired; others keep-until-confirmed-closure); disabled sources stay disabled |
| Canonical URL matching requires posting-level identity evidence; adversarial tests (generic careers, shared landing, distinct requisitions); board-ID rule retained; ADR recorded; M03 persistent-rejection documented | Met | ADR 0003 + `test_matching.py` ADR 0003 block; M03 requirement noted in ADR/SOURCES |
| Geo classifier adversarial corrections + regression tests, no LLM | Met | `test_geo.py` M02D block (except-Denmark, not-supported, mixed alternatives, conjunctive tz) |
| Dashboard: source health integrated, publication/first-discovery/last-observation/verification kept distinct, day-precision publication fix, no substantial redesign | Met | SourcesPanel + `published_at_precision` on Job + frontend tests; styles reused |
| Seven-day evaluation: reproducible commands + metrics, non-blocking | Met | started live (§2); recipe in DEVELOPMENT.md; `eval-report` |
| Roadmap: Copenhagen priority for M04, ATS registry expansion prep, M06 split, scraping/LinkedIn deferred | Met | ROADMAP.md + SOURCES.md updated; no new ATS adapters implemented |
| Verification: format/lint/strict types/db tests/frontend typecheck+tests+build; migrations existing + clean DB; bounded live demo; docs + dated report; branch, no merge, no M03 | Met | §1–2 + this report; branch pushed, PR opened, not merged |

## 4. Implemented vs live-verified vs outstanding

- **Implemented (code + tests):** all of §3 except where noted. **Live-verified:** schedule ticks with rotation + cadence skips, `ingest --all` skips, exit 4/2, `/sources`, `eval-report`, retention dry-run/applied (0 expired), ledger rows, serve smoke, migration on existing + clean DB. **Outstanding operational evaluation:** the seven-day observation itself (running now, non-blocking; report due with M03 review). Live retention removal count is 0 today because nothing has expired yet — the path is test-proven and will fire in the evaluation window (earliest expiry 2026-12-10).

## 5. Owned decisions, deviations, open questions

- **Removal audit instead of FK change:** match rows that cascade-delete with a removed occurrence/vacancy are snapshotted into `occurrence_removals.detail` (full evidence incl. absorbed-vacancy snapshot), keeping `vacancy_matches` semantics unchanged and the decision reconstructable.
- **Ledger = source level** (the appropriate level for all current providers — limits are per source/IP); rows carry host for future host-level use and are pruned after 30 days.
- **Window caps encoded in config** (freehire 280/60 s under the guest 300/60 s; jobicy 25/60 s; remotive 4/86400 s) in addition to intervals + run cadences; the stricter of gate/ledger always applies, bounded by the run budget.
- **Rotation default for `--all`/schedule only**; single-source `ingest` keeps `--scope default` unless `next` is explicit.
- **`ingest --all` exit code:** cadence/disabled skips are normal operation (exit unaffected); 1 if any attempted run partial/failed; 2 config errors; 3 lock busy. Single-source exit 4 preserved.
- **Geo:** alternatives within a restriction are OR; separate mandatory restriction kinds (locations vs timezones) are AND (broad geography + restrictive mandatory timezone = ineligible); "except/not supported Denmark" = exclusion; unrecognized alternatives → unknown. No LLM classification introduced.
- **Deviation:** none beyond the brief. `config.toml` (git-ignored) was refreshed from the new example for the live runs.
- **Open questions for review:** (1) persistent rejection of incorrect matches (blocklist preventing re-application of a reversed match) is documented as an M03 requirement, not implemented now; (2) whether `/jobs` `q` should also search occurrence-level text now that vacancies can have several occurrences (carried from M02C); (3) Jobicy confirmed-closure removal via its status API is M03 lifecycle work — retention keeps rows until then; (4) whether the schedule should also run a Jobicy status check pass in M03.

## Handoff

Branch `feat/m02d-operational-ingestion` pushed with focused commits (schema → operational core → health API → corrections → dashboard → config → docs). All checks green locally (§1); live bounded verification recorded in §2; seven-day evaluation running non-blocking. Not merged; M03 not started. Awaiting Codex review.

## Addendum — PR #6 review fixes (2026-12-03, after Codex review of `b147c75`)

All four P2 findings fixed in `fix(m02d): address PR #6 review findings`; suite grew from 234 to 242 tests (ruff/mypy clean, frontend unchanged and green):

1. **Geo negation only excludes Denmark when it targets Denmark** (`geo.py`): the exclusion word must now be adjacent to the DK/DENMARK token, so `Worldwide except Denmark` / `Denmark not supported` / `Not Denmark` are exclusions, but `Denmark (not Copenhagen)` and `Denmark or Sweden (excluding Norway)` keep Denmark permitted (previously misclassified ineligible, hiding jobs from the remote view). Regression cases added to `test_geo.py`.
2. **Retention for disabled sources in scheduled passes** (`scheduler.py`): `run_all_pass` now applies retention to ALL configured sources with a policy, not only enabled ones — disabling acquisition does not remove a previously ingested source's retention obligations. Regression test: a disabled source's expired stored occurrence is removed during a pass that makes zero requests to it.
3. **Shutdown event checked between source runs** (`scheduler.py`): `run_all_pass` takes `stop_event` and stops after the current source when it is set, instead of starting every remaining enabled source; `run_schedule` passes its event through. Regression test: a signal during the first source's run leaves the remaining sources unstarted with zero requests.
4. **First-request timeout shrinks after persisted pacing** (`providers/base.py`): the gate now recomputes the client timeout whenever a remaining-budget hook exists, including on a fresh provider's first request, so a cross-invocation ledger wait can no longer push a request past the run budget. Regression test: 9 s persisted wait in a 10 s budget leaves a 1 s request timeout.

Test-harness note: the two pre-existing `test_pacing.py` service tests gained the standard `session_factory` fixture so the new `provider_requests` ledger is truncated between tests (assertions unchanged); all other pre-M02D tests remain unmodified.
