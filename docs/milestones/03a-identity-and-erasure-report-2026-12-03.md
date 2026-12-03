# M03A completion report — identity and erasure — 2026-12-03

Implementer: Mistral. Reviewer: Codex (pending). Branch: `feat/m03a-identity-and-erasure` from `docs/m03-architecture` @ `032e503` (the approved planning commit, itself on merged main `b70488d`). Not merged; M03B/M03C not started. Commits: `0b0bc13` schema (migration `0004_identity_and_erasure`) + config, `3c0f09f` planner/corrections/erasure/lock/API, `f2e8dee` tests, `2cc60d8` dashboard, `81d39e6` review fixes (edge repair on unchanged groups, unique legacy alias claims), `232b8ee` docs + this report, `0d78b8b` PR #7 review fixes (see addendum).

## 1. Verification commands and exact results (2026-12-03 UTC, dev Mac)

Setup: `uv sync --locked`; `docker compose up -d db` (postgres:17, 127.0.0.1:5432); `cp config.example.toml config.toml`; `PYTHONPATH=$PWD` for CLI runs (macOS `.pth` workaround).

| Check | Command | Result |
| --- | --- | --- |
| Format | `uv run ruff format --check` | 84 files already formatted |
| Lint | `uv run ruff check` | All checks passed |
| Types (backend) | `uv run mypy` | Success: no issues in 34 source files (strict) |
| Tests (backend) | `ROLERADAR_TEST_DATABASE_URL=…roleradar_test uv run pytest` | **274 passed** (242 pre-M03A adapted + 32 new), disposable PostgreSQL 17 |
| Types (frontend) | `cd frontend && npm run typecheck` | clean |
| Tests (frontend) | `cd frontend && npm test` | **18 passed** |
| Build (frontend) | `cd frontend && npm run build` | built (dist) |

New backend tests: `tests/test_m03a_identity.py` (14: determinism across all 24 ingestion permutations, out-of-group candidate behind in-group hit, two multi-member groups, transitive A–B–C rejection abstention, rejection surviving replay + third-party bridge, reviewed two-way split + exact-cover refusal, incompatible keys, repost distinctness, legacy membership recomputed from positive evidence, Himalayas exclusion/detach, stable handles/aliases/API resolution), `tests/test_m03a_erasure.py` (5: full-store scrub scan, allowlisted audit columns, correction→purge→reingestion, fresh handle on reingestion, API content-free + read-time expiry, surviving independent provenance), `tests/test_m03a_lock.py` (4: contention, exception release, stale-run reconciliation, dry-run consistency + committed-read), `tests/test_migration_m03a.py` (1: populated synthetic 0003→0004 on a dedicated database), `tests/test_m03a_labelled_set.py` (1: labelled identity set). `tests/test_matching.py` rewritten onto the planner API; `tests/test_operational.py` retention tests updated to the new removal semantics.

## 2. Migrations

- **Clean database** (`roleradar_m03a_clean`): `alembic upgrade head` ran `0001→0002→0003→0004`, run twice, `alembic current` = `0004_identity_and_erasure (head)`.
- **Populated synthetic 0003** (`tests/test_migration_m03a.py`, dedicated DB `roleradar_m03a_migration`): multi-occurrence group, an active match with an absorbed-vacancy snapshot carrying a restricted Himalayas URL, a reversed match whose foreign endpoint is a restricted URL, a legacy `occurrence_removals` row with restricted payload, one expired + one valid Himalayas row. After `upgrade head` (twice): restricted value scrubbed from every table after the retention purge (full information_schema text/varchar/jsonb scan = 0 hits; no hash/snapshot), active match migrated to a typed `match_edges` row (`migrated_from: vacancy_matches`), reversed URL-endpoint match scrubbed, absorbed handle recovered as a `resolvable` alias (claims agreeing on target+anchor), removal audit converted to allowlist-only counts (`external_id`/`vacancy_id`/`detail` columns dropped), anchor + `first_discovered_at` backfilled, valid Himalayas row's key and link survive upgrade and replay (first observation preserved, no reassignment). Reconcile afterwards recomputes groups from positive evidence only.
- **Existing live catalog** (`roleradar`, 1390 vacancies / 1391 occurrences / 2 legacy match rows / 0 removal audits before): scheduler verified stopped first (see §5); disposable preview copy `roleradar_m03a_preview` (`CREATE DATABASE … TEMPLATE roleradar`) upgraded and reconciled dry-run **before** touching live; then live `alembic upgrade head` applied `0003→0004`, second run no-op, `alembic current` = head.

## 3. Live catalog verification (2026-12-03 UTC, scheduler stopped)

- `reconcile-matches --dry-run` on the preview copy: `groups=1390 unchanged=1390 merges=0 splits=0 abstains=0 blocked_edges=0`, DB unchanged after rollback (counts identical).
- Live: `reconcile-matches --dry-run` then applied → `groups=1390 unchanged=1389 … edges_written=1`; a second applied pass wrote nothing (idempotent). Final counts: 1390 vacancies / 1391 occurrences / 1 `match_edges` row (typed, `rule=upstream_board_id`, `rule_version=m03a.1`, explicit endpoints `ashby-teton:f157…` ↔ `freehire:software-engineer-product-teton-e46kmust`) / 1 `vacancy_aliases` row (old id 86 → 57, `resolvable`) / 0 content-free. The 2 legacy `vacancy_matches` rows reviewed: one reversed (history, not migrated), one active but a self-edge (scrubbed, not migrated); the planner re-derived the single supported edge from positive evidence — legacy membership did not certify it. Zero false merges on the live catalog.
- `matches inspect --vacancy 57` shows members, the accepted edge with rule/version/evidence, blocked edges, aliases, plan groups.
- API smoke (preview): `GET /jobs/86` → 200, resolves to id 57 with `resolved_from=86`; `GET /jobs/57` → `state=active`, `first_discovered_at` set, `field_provenance.title.source_key=ashby-teton`; `GET /jobs` total=1390 (content-free excluded); `GET /jobs/999999` → 404.
- `retention --all --dry-run` and `--all`: **0 removals** — correct: 0 stored Himalayas occurrences are expired yet (earliest expiry 2026-12-10; today 2026-12-03). Restricted scan on live DB: 0 hits for `himalayas.app` in `match_edges.evidence` and 0 URL-shaped values in `occurrence_removals` after upgrade.
- Planner cost at catalog size (measured on the preview copy, 1390 vacancies / 1391 occurrences — larger than M02C's 964): `plan_catalog` read pass **56.7 ms**; full `reconcile` (plan + apply, rolled back) **376.8 ms**, `unchanged=1390`. Writes are scoped to changed groups.

## 4. Identity evaluation (labelled review set)

`tests/test_m03a_labelled_set.py`: 19 synthetic cases, **33 labelled pairs** (≥30 required), labels independent of predictions (posting IDs / official URLs): mirrors, ATS-URL corroboration, canonical Greenhouse/Lever URLs, near-miss requisition IDs, same-title distinct postings, reposts, conflicting ID-vs-URL (indeterminate), generic careers page, shared apply landing, provider-host URL, absent evidence, transitive groups/bridges, cross-board namespaces, different ATS vendors, Himalayas exclusion. Scored: **TP=14, FP=0, FN=0, TN=17 (2 indeterminate pairs excluded from denominators), precision=1.0, recall=1.0, unresolved=[]** — zero false merges, no unreviewed predicted merge; every predicted merge in the set is a labelled same pair. Sample composition: synthetic fixtures in Git; a small synthetic-only result establishes behavior on that set and cannot estimate market-wide precision. Real-example private review (source terms permitting) remains a Codex review item with separately reported aggregate counts.

## 5. Operational evaluation status (Sol's finding confirmed and corrected)

Re-checked before any migration/live write: no `roleradar schedule`/`ingest` process, no launchd job, and `/tmp/roleradar-schedule.log` was **empty (0 bytes)** — the seven-day evaluation recorded as started in the M02D report was not actually running; existing run records remain the only evidence of prior activity, and no cause is assigned to the gap.

After M03A verification the evaluation was restarted with the corrected implementation, in two attempts:

1. 2026-12-03 16:42 UTC, `nohup uv run roleradar schedule --tick-seconds 300 --max-pages 2 > /tmp/roleradar-schedule.log 2>&1 &` — its first tick **did** run all 9 enabled sources (all `completed`, 0 retries; `ingestion_runs` ids 30–40), but the process did not survive the launching shell: on re-inspection there was no `roleradar schedule` process and the log was again 0 bytes. The run records in `ingestion_runs` persisted; the process did not.
2. 2026-12-03 17:19 UTC, restarted as a persistent background process (Runtime process manager, survives across sessions): `PYTHONUNBUFFERED=1 PYTHONPATH=$PWD uv run roleradar schedule --tick-seconds 300 --max-pages 2 >> /tmp/roleradar-schedule.log 2>&1`, **pid 88756**, still running at handback. `PYTHONUNBUFFERED=1` was added so the log populates immediately (the earlier empty log was partly Python stdout buffering). Evidence of life: full pass at 17:17:35 UTC (`ingestion_runs` ids 37–40: himalayas, jobicy, remoteok, weworkremotely all `finished/completed`; freehire re-ran to `completed`), then the persistent instance's tick 1 at 17:19:00 UTC finished exit 0 with every source correctly skipped on cadence (min run interval 3600 s per source, 21600 s for remotive; zero requests made — expected, since the 17:17 pass just ran them). `/tmp/roleradar-schedule.log` now records each tick line.

Metrics via `roleradar eval-report --days 7`; report due ~2026-12-10. The evaluation remains **non-blocking**. Operational note: the scheduler must not run during schema migrations (verified stopped before `0003→0004` on live); it is running now that migrations are complete.

## 6. Acceptance criteria mapping (M03A batch)

| Requirement | Status | Evidence |
| --- | --- | --- |
| One locked partition planner for ingest + reconcile | Met | `catalog/planner.py` shared by `apply_page`, `reconcile-matches`, `matches *`, purge; all under `IngestionLock` (owned AUTOCOMMIT connection) — §2 tests `test_m03a_lock.py` |
| Deterministic across ingestion orders / multi-occurrence groups | Met | 24-permutation test; stable keys only; measured §3 |
| Stable vacancy references for future saved/apply data | Met | handles never reassigned/deleted; merges keep earliest handle; `vacancy_aliases` resolve old IDs (API `resolved_from`); splits keep anchor handle + restore absorbed handles; content-free handles for erased groups; no FK cascades into future user records |
| Rejected relationships persisted + never auto-reapplied, incl. transitive | Met | `match_rejections` unique canonical pairs; planner skips rejected edges and abstains components still connecting a rejected pair; replay/reconcile/third-party-bridge tests |
| Correction commands (reject/split/reverse/inspect, dry-run, idempotent) | Met | `matches reject/reverse/split/inspect` under lock; split records all cross-pairs (kind=partition), exact-cover validation; reverse requires verified endpoints else explicit endpoints/partition |
| Erasure: allowlisted removal audit, scrub restricted data from audits/evidence/snapshots/derived fields; preserve permitted operational metadata | Met | migration 0004 scrubs legacy `detail`/`external_id`/`vacancy_id`; purge deletes edges on either endpoint, scrubs URL-shaped rejection endpoints, full-store scan = 0 hits; audit row = source/time/reason/counts only |
| Himalayas excluded from auto cross-source matching; acquisition/dedup/retention unimpaired | Met | `auto_match=false` config + register entry; tests cover no-merge, same-source dedup, retention, detach-on-reconcile |
| Existing matches reviewed for compatibility | Met | §3 live review + reconcile; unsupported legacy membership recomputed from positive evidence (test) |
| Lock coordinates reconciliation/retention/corrections/ingestion | Met | all CLI writer paths take the lock; AUTOCOMMIT owned connection never returns a held lock to the pool; contention/exception/dry-run tests |
| Migrations on clean + existing databases | Met | §2 |
| Adversarial tests (groups, conflicts, rejection, replay, reversal, stable refs, retention scrubbing, concurrency) | Met | §1 test list, 271 passed |
| Backend + frontend checks | Met | §1 |
| No fuzzy/ML entity resolution | Met | planner is exact-key only; labelled set FP=0 |
| Dated report, focused commits, PR for review, no merge | Met | this report; branch pushed, PR opened, not merged |

## 7. Deviations, assumptions, outstanding issues

- **Deviation:** emptied vacancies are kept as content-free handles instead of being deleted (ADR 0004 stable-handle rule) — supersedes the M02D "delete empty vacancy" behavior and its tests were updated accordingly.
- **Assumption:** `match_rejections` endpoints are stored as opaque `(source_key, external_id)` text pairs — permitted for non-erasure sources; URL-shaped endpoints (required-erasure sources) are scrubbed on purge, and Himalayas additionally cannot match at all (`auto_match=false`), so reingestion cannot recreate a rejected match.
- **Assumption:** the typed ATS posting rule is config-driven (`[[matching.ats_posting_rules]]`, default = Ashby `jobs.ashbyhq.com/<tenant>/<uuid>` → `ashby-<tenant>` namespace), recorded in SOURCES.md per AGENTS.md.
- **Outstanding:** formal real-example labelled review (private, source-terms permitting) with separately reported aggregate counts remains for the M03 review; M03B (availability/discovery) and M03C (operational closeout) intentionally not started; seven-day evaluation report due ~2026-12-10 (running, non-blocking); `/jobs` `q` occurrence-level search question carried from M02C remains open.

## Handoff

Branch `feat/m03a-identity-and-erasure` (7 focused commits on top of `032e503`) pushed; PR #7 opened for Codex review; **not merged**. All checks green locally (§1: ruff format 84 files, ruff/mypy clean, 274 backend tests, 18 frontend tests + build); live catalog upgraded to `0004` and reconciled with zero false merges; scheduler running persistently (pid 88756) for the seven-day evaluation (§5). Awaiting Codex review.

## Addendum — PR #7 review fixes (2026-12-03, after Codex review of `232b8ee`)

All three Codex findings fixed in `fix(m03a): address PR #7 review findings`; suite grew from 271 to 274 tests (ruff/mypy clean, frontend unchanged and green):

1. **P1 — expired restricted claims leaked through the cached read projection** (`api/app.py`): `to_job` now builds the entire response from SURVIVING VISIBLE occurrences via the shared resolver (`resolve_projection` in `catalog/service.py`, also used by the persisted `refresh_vacancy`). With no visible occurrence left, the detail returns an explicit content-free result (null title, no provenance, no occurrence array). Regression test asserts the response body contains neither the restricted title nor the URL-shaped external ID, and that a multi-source vacancy re-resolves title/provenance from the surviving source.
2. **P2 — split destination projection left stale** (`catalog/planner.py`): the branch assigning a group to an existing handle when that handle is not the split keeper now marks the destination `affected`, so its title/provenance/eligibility/first-discovery are refreshed after members transfer. Regression test covers {A,B}|{C} → {A}|{B,C} with the anchor keeping the first handle.
3. **P2 — review-needed alias followed its anchor** (`api/app.py`): `_resolve_alias` now checks `review_needed` before following the anchor occurrence, so ambiguous migrated handles return the explicit 404 review-needed result instead of an arbitrary redirect. Regression test: alias with surviving anchor + review_needed → 404.
