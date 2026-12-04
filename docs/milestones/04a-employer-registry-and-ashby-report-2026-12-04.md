# M04A completion report — employer registry and Ashby — 2026-12-04 UTC

Implementation branch: `feat/m04a-employer-registry-and-ashby`, base `81af4d6`
(approved M04 planning on merged M03C `03f6839`), implementation head `1cc097f`
+ this report. Brief: [04a-employer-registry-and-ashby.md](04a-employer-registry-and-ashby.md);
decision: [ADR 0006](../decisions/0006-employer-board-identity.md). For Codex
review; not merged. The owner authorizes deployment/publication/merge.

## 1. What was implemented

- **Typed employer/board registry in config** (`[[employers]]` / `[[boards]]` in
  `config.example.toml`, parsed and validated in the new `roleradar/registry.py`):
  stable employer keys with dated evidence and aliases (display/evaluation
  only), unique board namespaces, unique `(vendor, endpoint_family, region,
  tenant, site_selector)` tuples in both directions, vendor/region/family/
  tenant charset validation from official evidence, required dated evidence,
  adoption states (`enabled`/`staged`/`lookup-only`/`blocked`/`retired`).
- **Namespaced policy linkage**: a board-scoped ATS source (kind `ashby`) must
  have its namespace registered; its `base_url` must equal the registry endpoint
  origin for the board's (vendor, family, region) and `adapter.board` the
  registered tenant; only state `enabled` may have `enabled = true`;
  `snapshot=complete_board` requires `snapshot_capable = true`. Non-ATS sources
  keep working from plain config.
- **Durable bindings** (migration `0006_board_bindings`, model `BoardBinding`):
  deterministic allowlist seeds for `ashby-teton`/`ashby-pandektes`; any other
  populated board-shaped namespace must have a reviewed config binding or the
  upgrade stops with a diagnostic. `sync_board_bindings` runs under the writer
  lock at the top of every writer command (ingest/schedule/retention/
  reconcile/matches) BEFORE any provider request or catalog mutation; a config
  edit reassigning a POPULATED namespace raises `BoardBindingConflictError`
  (CLI exit 2) with an actionable message, before any write. Rebinding is
  allowed only before first acquisition. Removing/pausing a board's fetch
  config preserves its binding, occurrences, match evidence and retention
  obligations. New CLI: `roleradar boards list` / `boards verify`.
- **Registry-resolved identity in the shared planner** (`_posting_keys`): a
  source namespace asserts an `ats_board` key only when registered (config
  merged with persisted `board_bindings`, persisted wins); upstream claims only
  through explicit per-aggregator per-vendor decoders
  (`[[matching.upstream_claims]]` — only Freehire→Ashby `tenant:UUID`, the M02C-
  verified contract; Greenhouse/Lever claims stay inert inspection evidence);
  typed ATS posting URLs only through strict vendor host profiles (exact host,
  https, no credentials/port, whole-ID segment, allowed route shape; tracking
  query and the evidenced `/apply` variant canonicalized) resolved to the exact
  registered (vendor, region, tenant). A regionless claim matching boards in
  several regions stays unresolved. The generic canonical-URL fallback no
  longer lists ATS hosts and never applies on an ATS posting host (audited:
  pre-M04A, `jobs.ashbyhq.com` was already provider-host-excluded, but
  `boards.greenhouse.io`/`jobs.lever.co` were not). Rule names, key domains and
  edge evidence shapes are unchanged, so historical match evidence stays
  compatible. Planner rule version bumped to `m04a.1`.
- **Staged candidates**: `ashby-toogoodtogo` and `ashby-corti` registered as
  `staged` with disabled, positive-only source entries (43200 s / 86400 s
  cadence defaults); `ashby-light-inc` `lookup-only`; Pleo employer-only
  (unverified association — no board, no source). Teton/Pandektes unchanged
  (enabled, 3600 s cadence, certified snapshot). Shared `ashby-posting-api`
  request group keeps the 60 s minimum; per-source run budget stays 90 s.
  Greenhouse/Lever vendor profiles are registered (hosts, regions, ID shapes)
  for M04B compatibility but have no adapter and can never be `enabled`.
- The Ashby adapter resolves its expected tenant through its registered binding
  for wrong-tenant snapshot drift detection.

## 2. Files and migration

- New: `roleradar/registry.py`, `alembic/versions/0006_board_bindings.py`,
  `tests/test_m04a_registry.py`, `tests/test_m04a_identity.py`,
  `tests/test_m04a_bindings.py`, `tests/test_m04a_ops.py`,
  `tests/test_migration_m04a.py`, `tests/legacy_planner_m03.py` (verbatim M03A
  planner copy used only for the partition comparison).
- Modified: `roleradar/models.py` (`BoardBinding`), `roleradar/config.py`
  (registry parsing/validation, `upstream_claims`, legacy `ats_posting_rules`
  handling, source↔board linkage, `matching_config`), `roleradar/catalog/planner.py`
  (registry-resolved keys, persisted-binding merge), `roleradar/providers/ashby.py`,
  `roleradar/ingestion/service.py` + `scheduler.py` (binding sync before runs),
  `roleradar/cli.py` (`boards` command, conflict exit 2), `config.example.toml`,
  `pyproject.toml` (ruff per-file-ignore for the legacy fixture), docs
  (SOURCES/DEVELOPMENT/ARCHITECTURE/ROADMAP), existing tests updated to
  registry-based `MatchingConfig` (`tests/conftest.py::registry_mc`).
- Migration: `0006_board_bindings` adds `board_bindings` (namespace PK, unique
  board-identity tuple, public non-secret JSONB payload, `populated`,
  `bound_at`, rule version `m04a.1`). Downgrade drops the table; the config
  registry still resolves the two known namespaces, so partitions are unchanged.

## 3. Verification commands and results (all run 2026-12-04 UTC)

| Check | Command | Result |
| --- | --- | --- |
| Format/lint/types | `uv run ruff format --check` / `ruff check` / `mypy` | clean (123 files / 38 source files) |
| Backend tests | `ROLERADAR_TEST_DATABASE_URL=...roleradar_test uv run pytest` | **377 passed** (M03 baseline 329 + 48 new/updated; 45 in the new M04A files) |
| Frontend | `cd frontend && npm run typecheck && npm test && npm run build` | tsc clean, 19 passed, build green |
| Clean migration ×2 | `alembic upgrade head` twice on fresh `roleradar_m04a_clean` | head `0006_board_bindings`; second run no-op; allowlist rows seeded (`ashby-teton`, `ashby-pandektes`, populated=f) |
| Populated fixture migration | `tests/test_migration_m04a.py` (own disposable DB, 0005 → head ×2) | all pre-existing rows unchanged; `ashby-teton` binding seeded + marked populated; stored `upstream_board_id` edge intact; planner reproduces the same 1-group/2-member partition with an EMPTY config view (persisted binding) in BOTH arrival orders; unregistered populated `ashby-rogue` stops the upgrade with a diagnostic naming the namespace and the required `[[boards]]` action |
| Scheduler state | `ops/scheduler.sh ensure-stopped`, `pgrep`, `launchctl list`, plist check | OK — no scheduler process, no loaded/keep-alive launchd job, no rendered LaunchAgent. Nothing was installed or started. The seven-day evaluation stays independent and non-blocking. |
| Live smoke (bounded) | isolated DB `roleradar_m04a_smoke`, scheduler stopped, `alembic upgrade head`, then one unfiltered metadata-only GET per approved board: `roleradar ingest --source ashby-teton --max-pages 1`, `... ashby-pandektes --max-pages 1` | both `completed`, 1 page each; 39 + 7 rows inserted, 0 rejected, 0 retries; snapshots `validated` (39/39 and 7/7 listed, 0 unlisted); immediate replay refused exit 4 with zero requests (3600 s cadence) |
| Read path | `roleradar serve` on the smoke DB: `/catalog/summary`, `/jobs?view=local`, `/sources/ashby-teton` | 46 vacancies / 46 occurrences; local view total 22; per-source health OK |
| Registry CLI | `roleradar boards list`, `roleradar boards verify` | all 5 registry boards shown with binding state; verify OK (exit 0); `ingest --source ashby-toogoodtogo` exits 2 with zero requests (staged) |
| Partition dry-run | `roleradar reconcile-matches --dry-run` on the smoke DB | 46 groups, 0 abstains, 0 blocked edges, all unchanged |

The private `roleradar` database was NOT modified (no migration, no live writes,
no reconcile); all persistence happened in disposable/isolated databases
(`roleradar_test`, `roleradar_m04a_clean`, `roleradar_m04a_smoke`,
`roleradar_m04a_migration`). Migration `0006` is ready to apply to the private
DB with the scheduler stopped (`ensure-stopped` verified above).

## 4. Namespace / key / tenant compatibility and partition diff

- `ashby-teton` / `ashby-pandektes` keep their namespaces, external IDs, board
  coverage baselines, source policies, request ledger rows, durable rejections,
  match evidence, aliases and handles. The M02C Freehire→Ashby match path is
  preserved through BOTH the upstream-claim decoder and the typed URL, in both
  arrival orders, replay- and reconcile-idempotent (tests
  `test_m04a_identity.py::test_freehire_ashby_match_both_orders_and_replay`,
  migration fixture test).
- Legacy-vs-new partition comparison on a representative synthetic set
  (`tests/legacy_planner_m03.py` vs the new planner; printed counts):
  **legacy 6 groups / 3 multi-groups / 8 clique edges → new 8 groups / 2
  multi-groups / 4 edges.** Supported links are identical (teton group
  {board, claim mirror, URL mirror}; greenhouse pair); the removed links are
  exactly the unsupported ones: an unverified `careersdenmark` Ashby claim
  (no decoder) and an unregistered-tenant Greenhouse URL. **Zero false
  automatic links** in the new planner (every new multi-member group is a subset
  of a legacy group), asserted in the test.
- Unrelated boards sharing a post ID, two brands under one employer, and the same
  tenant string in different Lever regions never merge; a regionless claim with
  two regional boards stays unresolved (tests in `test_m04a_identity.py`).
- Misleading arbitrary namespaces resolve through the registry (lookup by
  namespace, not key prefix); similar-looking unregistered keys assert no board
  identity.

## 5. Registered vs staged/approved/attempted boards; rights and retention gates

| Board | Registry state | Source | Requests in this batch | Rights/retention gate |
| --- | --- | --- | --- | --- |
| `ashby-teton` | enabled, snapshot-capable | enabled (3600 s) | 1 GET (live smoke) | existing M02A/M03 basis; unchanged |
| `ashby-pandektes` | enabled, snapshot-capable | enabled (3600 s) | 1 GET (live smoke) | existing M02A/M03 basis; unchanged |
| `ashby-toogoodtogo` | staged | disabled (43200 s default, positive-only) | 0 | OPEN: no recorded basis for unattended local metadata acquisition + retention (ATS evidence register: no reviewed doc grants independent historical retention). Enable only after the rights review; first rollout ≤ 3 additional Ashby boards per pass. |
| `ashby-corti` | staged | disabled (86400 s default, positive-only) | 0 | OPEN: same rights gate; probe also showed mode field absent (6/6) — workplace-known/mode-unknown case. |
| `ashby-light-inc` | lookup-only | disabled (86400 s) | 0 | 0 core hits in the bounded probe; recheck if Danish engineering yield changes. |
| Pleo | no board (employer only) | none | 0 | Association with Ashby `pleo` unverified (custom career-page posting IDs differ); revisit only with a current employer-controlled apply link or same-post ID. |

**Enabled boards: 2** (unchanged). **Observed incremental production yield of
M04A: 0 new vacancies** — no new board cleared the rights gate, so no
production catalog change was made; the live smoke on the isolated DB only
reproduced the existing boards (gross counts below). This matches the brief's
"registry + tested, access-gated config is a complete first batch" clause.

## 6. Safe live counts (isolated smoke DB `roleradar_m04a_smoke`, 2026-12-04 00:26–00:28 UTC)

Gross counts only; no raw payloads, IDs or description content. Per source:
`ashby-teton` 39 rows (17 with Copenhagen in location/geography text, 39 with
employment type, 30 with work mode), `ashby-pandektes` 7 rows (5 Copenhagen
text, 7 with type, 7 with mode). Read view: 46 vacancies, `view=local` 22
(all Copenhagen text), title-screen engineering candidates 12 of 22 local.
Denmark eligibility unknown on all (no restriction evidence — unknown, not
excluded). Missing employment type/seniority/experience remain unknown
evidence; title-screened candidates are NOT confirmed suitable vacancies.

## 7. Request / cadence / lock measurements and limits

- Live smoke ledger: exactly 2 requests, both under group `ashby-posting-api`,
  timestamps 60.008 s apart (2026-12-04 00:26:38.2 → 00:27:38.2) — the shared
  60 s Ashby minimum held across invocations; run elapsed 451 ms (teton) and
  57 147 ms (pandektes, i.e. the 60 s group wait inside the 90 s per-source
  budget), 0 retries; replay refused (exit 4, zero requests).
- Fake-clock smoke (`tests/test_m04a_ops.py`, current 2 enabled + 3 staged
  boards + other due sources): pass duration 120.0 s fake, request wait 120.0 s
  (two 60 s group waits), work 0 s (mocked transport); Ashby ledger times
  60 s apart; pandektes 429→retry completed within budget (`retry_count=1`);
  staged boards zero requests and no run records; due non-Ashby source serviced;
  immediate second pass = cadence-skips with zero Ashby requests (no catch-up);
  pass-wide retention removed the expired Himalayas row; adapter failure
  isolated (`page_failed`, pass continued, exit 1); worst late source = the
  second Ashby board, started ≥ 60 s after the first. New positive-only board:
  no coverage baseline, no missing/unlisted facts; certified board still
  quarantines a wrong-tenant snapshot (`quarantined_drift`, nothing ingested).
- Freshness: 7-day observation default tolerates the proposed 12 h/24 h board
  cadences and one missed pass (24 h × 2 = 48 h ≪ 7 d). Existing boards keep
  3600 s during the compatibility check. M03C failure-isolation and shutdown
  semantics unchanged (regression tests pass); no scheduler change (M04C owns
  that).

## 8. Rollout and disable procedure

- Apply to the private DB with the scheduler stopped:
  `ops/scheduler.sh ensure-stopped && uv run alembic upgrade head`
  (verified on clean DB twice and on a populated fixture). Rollback:
  `uv run alembic downgrade -1` (drops `board_bindings`; config registry still
  resolves the known namespaces, partitions unchanged).
- Config upgrade: copy the new `config.example.toml` registry tables into
  `config.toml` (done locally); validate with `roleradar boards verify`.
- Enabling a staged board later: record the rights/retention basis in
  `docs/SOURCES.md`, flip the board to `state = "enabled"` +
  `snapshot_capable` only after omission validation review, set
  `enabled = true` (≤ 3 additional Ashby boards per pass), keep the 60 s group
  minimum and 90 s budget, positive-only until certified.
- Disable: `enabled = false` (zero requests, binding/evidence/retention
  obligations preserved) or remove the source entry (binding stays in
  `board_bindings`); retiring a board never detaches lawful links.

## 9. Risks and reviewer decisions

- The registry is config-driven and credential-free; board metadata in
  `board_bindings` carries no vacancy URLs, posting IDs or provider content.
- Upstream claims are now strictly per-aggregator decoders: only Freehire→Ashby
  is verified; other aggregators' ATS-shaped claims stay inspection evidence
  (behavior change vs M03 prefix inference, intentional per ADR 0006).
- Typed ATS URL variants are canonicalized only where evidenced (`?query`,
  `/apply`); ports/credentials/subdomains/extra segments are rejected.
- An occurrence asserting two different strong ATS keys abstains
  (contradiction quarantine) — covered in the labelled set.
- Open gates for M04B: Lever/Greenhouse adapters + per-vendor rights, tenant/
  region verification (spektr EU hosted link vs read API, SEB EU endpoint),
  post-vs-internal ID distinction; Pleo association verification; TGTG/Corti
  rights+retention review; launchd install/start remains owner-authorized and
  unverified (nothing installed here); seven-day evaluation still open.
- Outstanding for M04B per the brief: Greenhouse/Lever production mappings,
  Teamtailor/Workday integrations, broad geo changes, employer discovery,
  description storage — all non-goals here and untouched.

## 10. Addendum — PR #10 review fixes (2026-12-04, commit after `ad2efe2`)

Addressed all seven unresolved review threads on PR #10:

- **Codex P1 (`roleradar/config.py` — replacement providers vs durable
  bindings).** The config-time check only examined boards still present in
  `[[boards]]`, and `_conflicts()` likewise, so a source reusing a
  durably-bound namespace for a different provider kind (e.g. a non-ATS
  source named `ashby-teton` after the board entry was removed) could write
  into collected evidence. Fix: `MatchingConfig.source_vendors` (source key →
  ATS vendor of its provider kind, `None` for non-ATS) is now assembled by
  `matching_config()` and validated against **all** `board_bindings` rows by
  `source_binding_conflicts()` inside `sync_board_bindings` /
  `verify_board_bindings`, which run under the writer lock before any provider
  request or catalog mutation on every mutating path (service run,
  `run_all_pass`, retention, reconcile-matches, matches CLI, `boards verify`).
  A mismatch raises `BoardBindingConflictError` (CLI exit 2) with an
  actionable message; `boards verify` reports it read-only. Tests:
  `test_source_reuse_of_bound_namespace_rejected_before_writes`,
  `test_service_run_fails_before_any_request_on_source_reuse` (zero requests,
  no run record).
- **Codex P2 (`roleradar/catalog/planner.py` — match eligibility of restored
  durable boards).** `matchable_sources` was built only from remaining source
  entries, so removing a board's source entry dropped its posting keys and
  split groups/removed match edges on the next plan. Fix:
  `MatchingConfig.non_matchable_sources` (sources with `auto_match = false`)
  is assembled alongside `matchable_sources`, and `with_persisted_boards()`
  now keeps every persisted namespace matchable unless explicitly excluded.
  Matching eligibility is thus preserved separately from fetch configuration.
  The `registry_mc()` test helper gained `non_matchable`/`source_vendors`
  parameters, and the removal test now passes a production-like explicit
  `matchable` set so the merge is actually exercised. Tests:
  `test_removing_board_from_config_preserves_evidence_and_obligations`
  (updated), `test_explicit_matching_exclusion_wins_over_persisted_binding`.
- **CodeQL 5-7 (`py/incomplete-url-substring-sanitization` in
  `tests/test_m04a_ops.py` and `tests/test_m04a_registry.py`).** Replaced
  substring URL checks with host-anchored comparison
  (`urlsplit(str(r.url)).hostname == "api.ashbyhq.com"`) and explicit host
  equality over the request-group host list.
- **CodeQL 3-4 (`py/clear-text-logging-sensitive-data` at
  `roleradar/cli.py` in `boards list`).** False positives of CodeQL's
  name heuristic (`maybePrivate` matches any identifier containing
  "employer"): the printed values are public registry metadata (employer
  keys, display names, board tenants), not personal data. Dismissed as
  false positive with this rationale on the alert threads; renaming the
  domain vocabulary ("employer registry", ADR 0006) was rejected as worse.

Re-verification after the fixes (2026-12-04 UTC): 380 tests passed
(3 new), `ruff format --check` / `ruff check` clean, `mypy` strict clean
(38 source files). No frontend files were touched in this round.
