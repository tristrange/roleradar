# M04E completion report — Lever live lookup (Veo, Inpay) — 2026-12-04 UTC

Implementation branch: `feat/m04e-lever-live-lookup`, base `954ec4f` (main with M04A
`c90f0fe` + M04B1 `954ec4f`) plus the approved planning documents carried from
`docs/source-adoption` (commit `d48fd8e`: ADR 0007, the 2026-12-04 adoption review,
the M04E brief, the M06A brief and the register/architecture/roadmap updates).
Brief: [04e-lever-live-lookup.md](04e-lever-live-lookup.md). Decision: [ADR 0007](../decisions/0007-source-use-by-acquisition-mode.md)
(mode C). Source register: [SOURCES.md](../SOURCES.md) "M04B1 Lever" section (M04E
pilot paragraph added). For Codex review; **not merged** — the owner authorizes
merge/deployment/rollout.

## 1. What was implemented

**Mandatory Lever correctness fixes first** (`roleradar/providers/lever.py`,
`roleradar/providers/base.py`):

1. **Hosted posting identity.** `_url_drift(url, external_id)` now also rejects a
   strictly typed hosted posting URL whose UUID contradicts the response posting ID
   with the fixed reason `posting url id mismatch` (no response values); unrelated
   good rows on the same page survive. Matching ID + tracking query forms and the
   canonical `/apply` variant still parse per the typed profile.
2. **Application URL identity.** `applyUrl` is validated independently against the
   expected tenant, region and posting UUID — including when `hostedUrl` is absent,
   and for foreign tenants that are not registered (`wrong tenant`); a matching
   hosted URL cannot mask a foreign apply URL. The evidenced `/apply` route and
   supported tracking queries are accepted; untyped routes on a Lever host and
   unrelated external URLs remain non-identity evidence (never rejected, never
   typed). Redirects are never followed (a 3xx fails the page).
3. **Cross-page observability (implemented as a small isolated correction).** The
   repeated-page guard is preserved (a whole repeated valid-UUID set, in any order,
   fails the traversal), and cross-page ID overlap is now tracked as a bare count
   (`last_page_overlap`, no identifiers, no closure/absence/completeness inference):
   a partially overlapping page advances by the raw page length and does not trigger
   the repeat failure; a duplicate within one page stays a per-row rejection.
   No snapshot is ever attached (positive-only preserved). The overlap metric is
   not exported — the live pilot is single-page; exporting it is deferred until a
   multi-page telemetry consumer exists (recorded as a gate in §6).
4. `MinIntervalGate.required_wait()` was factored out (pure read, no side effects)
   so the live surface can answer cooldowns promptly with zero dispatch;
   `respect()` behavior is unchanged (all existing pacing tests pass).

**Mode-C live lookup (ADR 0007 C)** — new `roleradar/live/service.py`, wired into
`roleradar/api/app.py` and `roleradar/cli.py`:

- **Dedicated reviewed allowlist**: top-level `[live_lookup]` table
  (`allow = ["lever-veo", "lever-inpay-2"]`, `dispatch_timeout_seconds = 10.0`,
  `page_limit = 100`) in `config.example.toml` and the private `config.toml`.
  Config-load validation rejects unknown keys, non-board/non-ATS sources,
  blocked/retired boards, duplicates and bad bounds. `enabled = false` on the Lever
  sources is untouched, so `ingest`/scheduler still make zero requests (exit 2,
  verified). SEB and any unapproved board are rejected before network dispatch
  (HTTP 403; unknown keys 404; the request schema accepts only a source key, so
  caller-supplied URLs are impossible — 422).
- **API**: `GET /live/boards` (server-resolved allowlist, read-only) and
  `POST /live/lookup` on the loopback app, both with `Cache-Control: no-store` +
  `Pragma: no-cache`, plus a local-origin guard (an `Origin` header, when present,
  must be loopback). Only the POST dispatches — page load, filter changes and
  background refresh send zero source requests (tested).
- **Bounded dispatch**: exactly one list-page attempt per click (position `None`,
  `skip=0`, `limit<=100` inside the adapter's 3 MB decoded-payload cap), no
  terminal request, no detail fetch, no retry; hard 10 s end-to-end cap via a
  remaining-budget hook on the provider gate plus a shrunk client timeout. A full
  page is reported `bounded`; a short page never certifies complete traversal.
  Empty reply → distinct `empty` status; sanitized error kinds only (`throttled`
  with `retry_after_seconds`, `transport`, `permanent_request`,
  `invalid_response`, `timeout`, `accounting_unavailable`,
  `adapter_error:<Type>`) — never messages, payloads, IDs or raw exceptions.
- **Shared budget/accounting boundary**: the lookup runs under the same PostgreSQL
  writer lock as ingestion and installs the same persistent request-ledger pacing
  hooks (source interval/window + the shared `lever-postings-api` group across both
  boards, both API hosts and all invocations). One concurrent dispatch only —
  `busy` on a held lock with zero dispatch; cooldown (source/group interval or
  window) returns promptly with a sanitized retry time and zero dispatch; each
  dispatched attempt is charged exactly once, success or failure (the gate records
  just before sending); a ledger/pacing database failure is a **closed gate**
  (`accounting_unavailable`, nothing dispatched unaccounted). Lookup and ingest
  cannot bypass each other's accounting (tested both directions).
- **Retry-After embargo**: a 429 with `Retry-After` sets an in-memory embargo
  keyed by the shared request group, so later clicks on ANY of the group's boards
  within it return cooldown with zero dispatch. Restart behavior (documented):
  the embargo does not survive a restart; the durable ledger pacing (30 s minimum
  interval + rolling window) still applies across restarts, and a fresh 429
  re-establishes the embargo. No response strings or IDs are persisted for pacing.
- **Nothing durable about content**: no ingestion run record, no catalog mutation,
  no identity evidence, no cache, no browser storage, no content-bearing logs. The
  page is parsed by the existing adapter and normalized in memory
  (`normalize_page`, same display fields as the read projection so a future
  deterministic ranking can reuse the normalization where permitted). Only
  validated, actionable original HTTPS posting/apply links are offered (strictly
  typed under the board's posting-host profile, matching tenant + posting UUID);
  untyped routes and external URLs are not offered as actions. Only allowlisted
  `provider_requests` rows (source, host, group, time) persist, pruned by the
  operational ledger retention even while scheduled ingestion is stopped.
- **Frontend** (small, consistent with the existing dashboard): `LiveLookupPanel`
  with one explicit button per allowlisted board, a separately labelled transient
  results area (lookup time, source attribution, title, observed workplace, explicit
  commitment/work mode, original listing/apply links opening in the browser on
  click), distinct loading/cooldown/busy/error/empty/bounded states, keyboard-
  accessible native controls, results kept in component state only (no-store
  fetches, no browser storage) with late-response guards, cleared on navigation,
  reload, explicit clear, a superseding lookup or after a 15-minute UI lifetime.
  The saved catalog is labelled separately ("Local catalog — saved in your
  database").

## 2. Verification (exact commands and results, 2026-12-04 UTC)

Backend (repo root, disposable migrated PostgreSQL 17 at
`ROLERADAR_TEST_DATABASE_URL=postgresql+psycopg://roleradar:roleradar@127.0.0.1:5432/roleradar_test`):

- `uv run ruff format --check` → 136 files already formatted, clean.
- `uv run ruff check` → All checks passed.
- `uv run mypy` → Success: no issues found in 41 source files (strict).
- `uv run alembic upgrade head` on the disposable test DB → at head (0006).
- `uv run pytest -p no:warnings --ignore="tests/test_m03c_availability 2.py"
  --ignore="tests/test_m03c_failures 2.py" --ignore="tests/test_m03c_ops 2.py"
  --ignore="tests/test_m03c_report 2.py"` → **454 passed in 14.46s**, 0 failed
  (418 baseline + 36 new: `tests/test_m04e_lever.py` 14, `tests/test_m04e_live.py`
  20 test functions / 22 items incl. the parametrized error-kind test). The four
  untracked stale duplicate files `tests/test_m03c_* 2.py` were excluded from the
  selection without removing them (pre-existing, fail identically on base).

Frontend (`frontend/`): `npm run typecheck` clean; `npm test` → 25 passed
(19 existing + 6 new M04E live-lookup tests); `npm run build` succeeded.

New regression coverage (synthetic fixtures + mocked HTTP only, no network):

- Lever identity: hosted UUID ≠ response ID rejected with good rows surviving;
  apply URL checked independently (wrong tenant incl. unregistered foreign tenant,
  wrong region, wrong UUID, hosted absent); `/apply` + tracking queries accepted;
  untyped/external URLs stay non-identity evidence; repeated ID set in a different
  order fails; partial overlap advances by raw page length with a bare overlap
  count; within-page duplicate stays a row rejection; redirect refused.
- Live lookup: allowlist refusals (SEB 403 / unknown 404 / URL body 422 /
  cross-origin 403) with zero requests; one page per click (single request,
  `mode=json&skip=0&limit=100`); 10 s cap (client timeout ≤ 10 s); capped page
  `bounded`; empty status; identity-contradiction row rejected in live results
  (`rejected_count=1`) with only validated links offered; cooldown makes zero
  provider requests and is shared across boards via the group; concurrent click →
  `busy` with zero dispatch; 429 charges once and embargoes all boards until
  Retry-After; lookup↔ingest share accounting both directions; ledger failure =
  closed gate; `ingest --source lever-veo` / `lever-inpay-2` → `SourceDisabledError`,
  zero requests, no run records; read routes (page load/filters) send zero source
  requests; `Cache-Control: no-store` on all `/live/*` responses.
- **Zero durable provider-content writes**: full-database before/after comparison
  around a synthetic lookup seeded with distinctive markers
  (`ZZSYNTH-MARKER-TITLE`, description/list/salary markers, synthetic UUIDs and
  apply URL) — only `provider_requests` changed (+1 row); a scan of every table's
  rows and the captured logs (`caplog` at DEBUG) finds no marker anywhere; no
  `ingestion_runs`, `source_occurrences`, `vacancies`, `board_coverage` or match
  rows are created.

**Running local UI with a mocked provider** (no real provider contact): served the
real app with `uvicorn` on `127.0.0.1:8123` against a fresh disposable migrated
database (`roleradar_m04e_smoke`, dropped afterwards), `frontend/dist` mounted,
and the Lever transport mocked with `tests/fixtures/lever/live_veo.json`:

- `GET /` → SPA served; `GET /health` → ok.
- `GET /live/boards` → 200, `cache-control: no-store, max-age=0`,
  `pragma: no-cache`, items = exactly `lever-inpay-2`, `lever-veo`.
- `POST /live/lookup {"source":"lever-veo"}` → 200, no-store headers, `status=ok`,
  `rows_returned=3`, `rejected_count=1` (the synthetic contradiction row), source
  attribution `lever-veo` / `Lever — Veo (staged)` / `https://jobs.lever.co/veo`,
  looked-up timestamp, items with title/workplace/geography/mode/commitment and the
  validated original listing/apply links; the untyped external apply URL is `null`.
  Exactly one provider request was dispatched:
  `GET https://api.lever.co/v0/postings/veo?mode=json&skip=0&limit=100`.
- Immediate second click and an `lever-inpay-2` click → `status=cooldown` with a
  sanitized retry time; the provider request log is unchanged (zero dispatch).
- `lever-seb` → 403, unknown key → 404, URL in body → 422, cross-origin → 403.
- DB after the smoke: `provider_requests` = 1 row (`lever-veo`, `api.lever.co`,
  group `lever-postings-api`); `source_occurrences` = 0, `ingestion_runs` = 0,
  `vacancies` = 0; a full-table marker scan finds no synthetic content.
- `uv run python -m roleradar.cli ingest --source lever-veo` (and `lever-inpay-2`)
  against the same DB → exit 2, "disabled … no requests were made"; the provider
  request log still shows only the single live lookup.

## 3. Status distinctions

*implemented* — Lever identity fixes, `[live_lookup]` allowlist + config validation,
`GET /live/boards` + `POST /live/lookup`, live lookup service, dashboard panel,
tests, docs; *staged* — `lever-veo`, `lever-inpay-2` (registry state unchanged);
*lookup-only* — `lever-seb` (still not allowlisted, rejected before dispatch);
*enabled* — none of the Lever sources (0 new boards enabled; Ashby's two remain the
only enabled boards); *live-verified* — NOT yet (the bounded live smoke is gated on
owner rollout approval, §6); *persisted* — no Lever/provider content anywhere, only
allowlisted request accounting (proven above). Scheduler untouched and stopped.

## 4. Out of scope (respected)

No merge into main; no Careers Denmark live lookup; no recurring Lever acquisition
or scheduler change (scheduler stays stopped); no metadata caching (mode B); no
M06A work on this branch; no employer/provider outreach (the bounded live smoke
needs separate owner rollout approval). Real postings and IDs are kept out of Git
and this report (synthetic fixtures only).

## 5. Rollback

Remove the entry from `[live_lookup].allow` in `config.toml` /
`config.example.toml` (config validation then rejects the route's dispatch; the
`POST /live/lookup` route disappears when the allowlist is empty). No data
rollback is needed because nothing provider-derived is persisted.

## 5a. Addendum — PR #12 Codex review fixes (2026-12-04, commit after `908c86f`)

All three P2 findings were addressed:

1. **Deadline enforced during response streaming.** New `MinIntervalGate.enforce_deadline(client)`
   raises `RunBudgetExceededError` once the remaining budget is exhausted and shrinks the client's
   per-read timeout to what is left; `LeverProvider.fetch_page()` calls it between streamed chunks,
   so a slow-drip response cannot exceed the 10 s lookup cap (or the run budget in ingestion) and
   hold the shared writer lock past its deadline. Tests: `test_slow_drip_response_cannot_run_past_the_deadline`
   (adapter) and `test_slow_drip_response_fails_at_the_ten_second_cap` (live service: sanitized
   `timeout`, one dispatched attempt charged once, stopped at the chunk past the cap).
2. **Transient state cleared on any in-app navigation.** The panel now observes the full
   `URLSearchParams` object (fresh on every `pushState` navigation — view/page/filter/detail — and
   on `popstate`), not just the popstate nonce, so catalog navigation, pagination and detail views
   clear live results and invalidate pending responses. Test extended to cover a view-tab click and
   a popstate.
3. **Disabled live surface is not an error.** `GET /live/boards` returning 404 (no
   `[live_lookup]` allowlist — default config or the documented rollback) now hides the panel
   entirely instead of showing a persistent error. New test with a 404 mock.

Re-verification after the fixes (2026-12-04 UTC): ruff format/check clean, mypy strict clean
(41 files), **456 pytest passed** on the disposable migrated PostgreSQL (2 new tests), frontend
typecheck clean, **26 vitest passed** (1 new), `npm run build` OK.

## 6. Remaining gates

1. **Bounded live smoke, after owner rollout approval**: one click per approved
   board (`lever-veo`, `lever-inpay-2`) within the shared 30 s pacing; then report
   gross and actionable results, provisional local occupation screen and explicit
   full-time counts, unknowns, spot-checked overlap, time to usable results,
   dispatched attempts and zero persistent provider-content rows; keep the
   graph/catalog impact separate from live discovery yield. Real postings/IDs stay
   out of Git and the report.
2. **Cross-page overlap metric export** is deferred until a multi-page Lever
   acquisition consumer exists (detection itself is implemented and tested);
   before any multi-page Lever acquisition the overlap handling must be re-reviewed.
3. Lever mode B (metadata cache) and mode A (persistent acquisition) remain
   unestablished — they need the written provider/employer answers described in
   the adoption review before any implementation.
4. Codex review of this branch; owner merge/rollout authorization.
